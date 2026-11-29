"""Official A001 sphere, contest 03.4 section search and 07.2 upper-half-space cut.

Run python -m experiments.contest.cell_section_clip_trial from the repository root.
Both edits start from the imported sphere. SQLite is reopened before a separate
source-mesh calculation checks the completed cell measurements.
"""

from contextlib import closing
import json
from math import ceil, floor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.world import read_json
from angrid.geometry.assets.source_mesh import load_source_part_mesh
from angrid.geometry.editing.mesh_partition import partition_mesh
from experiments.contest.cell_slice_trial import SOURCE, TARGET, mesh_reference
from experiments.replay.contest_mesh_edits import CUT_HEIGHT_M, UP, call


BUDGET = 65536


def import_sphere(session, entity, pitch):
    asset = call(session, "import_model", source_path=SOURCE, voxel_size_m=pitch, part_ids=["A001"])
    call(session, "instantiate_geometry_asset", base_version=session.world["version"],
         entity_id=entity, asset_ref=asset["asset_ref"], translation_m=[0, 0, 0])
    return {"entity_id": entity, "part_id": "A001", "asset_ref": asset["asset_ref"]}


def measure(session, selection, plane=None):
    args = {} if plane is None else {"slice_m": plane}
    result = call(session, "geometry-measure-cells", selection=selection, axis="z", max_nodes=BUDGET, **args)
    assert result["traversal"]["complete"] and result["source_triangle_reads"] == 0
    return result


def section_trial(session, selection):
    measurement = measure(session, selection)
    support = measurement["support_intervals_m"]["z"]
    bottom = support["min"]
    upper_center = (bottom[1] + support["max"][1]) / 2
    traversals = {}

    def search(name, window=None):
        args = {} if window is None else {"position_range_m": window}
        result = call(session, "geometry-find-cell-sections", selection=selection, target_area_m2=TARGET,
                      axis="z", max_nodes=BUDGET, **args)
        stats = result["traversal"]
        assert stats["complete"] and result["source_triangle_reads"] == 0
        traversals[name] = {"z_range_m": result["search_range_m"], "node_reads": stats["node_reads"],
                            "visited_nodes": stats["visited_nodes"], "candidate_band_count": len(result["bands"])}
        return result["bands"]

    full = search("whole_root")
    lower = search("lower_half", [bottom[0], upper_center])
    assert lower and lower == [b for b in full if b["position_range_m"][1] <= upper_center]
    # Round the candidate span outwards to a centimetre for a repeatable local query.
    narrow = [floor(100 * lower[0]["position_range_m"][0]) / 100,
              ceil(100 * lower[-1]["position_range_m"][1]) / 100]
    local = search("candidate_window", narrow)
    assert local == lower
    assert traversals["candidate_window"]["node_reads"] < traversals["lower_half"]["node_reads"]
    assert traversals["lower_half"]["node_reads"] < traversals["whole_root"]["node_reads"]
    recuts = []
    for band in lower:
        lo, hi = band["position_range_m"]
        measured = measure(session, selection, band["sample_position_m"])["section"]["area_interval_m2"]
        assert measured == band["area_interval_m2"] and measured[0] <= TARGET <= measured[1]
        recuts.append({**band, "height_above_bottom_interval_m": [lo - bottom[1], hi - bottom[0]],
                       "recut_area_interval_m2": measured})
    return {"cell_size_m": measurement["finest_cell_size_m"], "target_area_m2": TARGET,
            "bottom_interval_m": bottom, "searches": traversals, "lower_bands": recuts}


def measure_cut(session, selection, plane):
    measured = measure(session, selection, plane)
    return {"cell_size_m": measured["finest_cell_size_m"], "volume_interval_m3": measured["volume_interval_m3"],
            "cut_area_interval_m2": measured["section"]["area_interval_m2"],
            "bottom_interval_m": measured["support_intervals_m"]["z"]["min"]}


def independent_reference(session, original, plane):
    with session.locked_store() as store:
        asset = store.get_asset(original["asset_ref"])
        source = store.surface_bytes(asset)
    section = mesh_reference(source, asset)
    mesh = load_source_part_mesh(source, asset, asset["parts"][0])
    _, _, split = partition_mesh(mesh, [0, 0, plane], UP)
    return {"method": "GLB triangle section and capped partition after voxel queries",
            "source_sha256": asset["source"]["sha256"], "section_z_interval_m": section["mesh_z_interval_m"],
            "height_above_bottom_m": section["mesh_height_above_bottom_m"],
            "cut_height_above_mesh_bottom_m": plane - float(mesh.bounds[0, 2]),
            "cut_area_m2": split["cap_area_m2"], "retained_volume_m3": split["positive_volume_m3"]}


def run(db):
    with closing(Session(read_json(EMPTY_WORLD), db_path=db)) as session:
        fine = import_sphere(session, "section-sphere", .03125)
        original = import_sphere(session, "cut-sphere", .0625)
        with patch.object(session._store, "surface_bytes", side_effect=AssertionError("source read in cell trial")):
            sections = section_trial(session, fine)
            measured = measure(session, original)
            bottom = measured["support_intervals_m"]["z"]["min"]
            plane = sum(bottom) / 2 + CUT_HEIGHT_M
            cuts = []
            for levels in (0, 1):
                asset = call(session, "geometry-clip-cells", selection=original, plane_point_m=[0, 0, plane],
                             plane_normal=UP, keep_side="positive", extra_levels=levels,
                             max_nodes=BUDGET, max_output_nodes=BUDGET)
                assert asset["source_triangle_reads"] == 0
                selection = {"entity_id": f"upper-{levels}", "asset_ref": asset["asset_ref"], "part_id": asset["part_id"]}
                call(session, "instantiate_geometry_asset", base_version=session.world["version"],
                     entity_id=selection["entity_id"], asset_ref=selection["asset_ref"], translation_m=[0, 0, 0])
                cuts.append((levels, selection, measure_cut(session, selection, plane)))
    with closing(Session(read_json(EMPTY_WORLD), db_path=db)) as reopened:
        trials = []
        with patch.object(reopened._store, "surface_bytes", side_effect=AssertionError("source read after reopen")):
            for levels, selection, before in cuts:
                after = measure_cut(reopened, selection, plane)
                assert after == before
                trials.append({"extra_levels": levels, "reopened": after, "matches_before_close": True})
        reference = independent_reference(reopened, original, plane)
    lo, hi = reference["section_z_interval_m"]
    assert any(b["position_range_m"][0] < lo <= hi < b["position_range_m"][1] for b in sections["lower_bands"])
    assert reference["cut_height_above_mesh_bottom_m"] == CUT_HEIGHT_M
    coarse, fine = [trial["reopened"] for trial in trials]
    for field, key in (("cut_area_interval_m2", "cut_area_m2"), ("volume_interval_m3", "retained_volume_m3")):
        assert coarse[field][0] <= fine[field][0] <= reference[key] <= fine[field][1] <= coarse[field][1]
    return {"source": SOURCE, "part_id": "A001", "coordinate_space": "asset_local", "query_source_triangle_reads": 0,
            "section_03_4": sections,
            "clip_07_2": {"input_cell_size_m": measured["finest_cell_size_m"], "original_bottom_interval_m": bottom,
                          "cut_z_m": plane, "keep_side": "+z", "trials": trials},
            "independent_reference": reference}


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        report = run(Path(folder) / "sphere.sqlite")
    print(json.dumps(report, indent=2, allow_nan=False))
