"""Replay scope choices on independent copies of the saved anonymous-room snapshot."""

from contextlib import closing, contextmanager
from hashlib import sha256
import json
from math import floor, ceil
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory

OUT = Path(__file__).resolve().parent
ROOT = OUT.parents[1]
sys.path.insert(0, str(ROOT))

from angrid.application.session import Session
from angrid.geometry.assets.voxel_assets import _decode_morton

BUNDLE = ROOT / "outputs/ai-execution-sample-20261128-f0f285b8"
SNAPSHOT = {"branch": "main", "step": 1}
PART = {"entity_id": "Q00", "part_id": "surface"}
COUNTERS = [
    "indexed_node_lookups", "indexed_node_db_reads", "manifest_node_records_loaded",
    "source_blob_reads", "source_scene_decodes", "indexed_surface_face_reads",
]


@contextmanager
def cold_session(document):
    with TemporaryDirectory() as directory:
        copy = Path(directory) / "room.angrid"
        with closing(sqlite3.connect(document.as_uri() + "?mode=ro", uri=True)) as src:
            with closing(sqlite3.connect(copy)) as dst:
                src.backup(dst)
        with closing(Session.from_record(None, db_path=copy)) as session:
            yield session


def digest(addresses):
    return sha256(json.dumps(sorted(addresses), separators=(",", ":")).encode()).hexdigest()


def main():
    historic = json.loads((BUNDLE / "task09-calls.json").read_text(encoding="utf-8"))
    calls = {item["id"]: item for item in historic}
    trial = json.loads((BUNDLE / "run.json").read_text(encoding="utf-8"))
    project = next(item for item in trial["projects"] if item["number"] == "09")
    document = BUNDLE / "workbench.sqlite3.documents" / (project["document"]["id"] + ".angrid")
    pose = calls[7]["args"]["instances"][0]
    assert pose.get("rotation_axes", [1, 2, 3]) == [1, 2, 3]
    world_z = calls[63]["args"]["plane_point_m"][2]
    local_z = world_z - pose["translation_m"][2]
    report = {"source_document": document.relative_to(ROOT).as_posix(), "snapshot": SNAPSHOT,
              "asset_ref": pose["asset_ref"], "world_z_m": world_z, "local_z_m": local_z,
              "steps": {}}

    def query(session, label, tool, **args):
        result = session.invoke(tool, {**SNAPSHOT, **args}, source_message=label)["result"]
        reads = result["geometry_reads"]
        walk = result.get("traversal", {})
        assert walk.get("complete", True)
        report["steps"][label] = {
            "tool": tool, "visited_nodes": walk.get("visited_nodes", 0),
            **{key: reads[key] for key in COUNTERS}}
        return result

    with cold_session(document) as session:
        old = query(session, "whole_part_with_section", "geometry-measure-cells",
                    selection=PART, axis="z", slice_m=local_z, max_nodes=65536)
        assert old["traversal"]["visited_nodes"] == calls[9]["result"]["traversal"]["visited_nodes"]

    with cold_session(document) as session:
        cut = query(session, "section_only", "geometry-measure-cells", measure="section",
                    selection=PART, axis="z", slice_m=local_z, max_nodes=65536)
    assert old["section"] == cut["section"]
    report["identical_section"] = old["section"]

    with cold_session(document) as session:
        all_cells = query(session, "reference_boundary_cells", "geometry-select-cells",
                          selection=PART, depth=6, states=["boundary"], max_nodes=65536)

    with cold_session(document) as session:
        whole_plane = query(session, "boundary_cells_on_plane", "geometry-select-cells",
                            selection=PART, depth=6, slice_m=local_z, states=["boundary"], max_nodes=65536)

    with cold_session(document) as session:
        bounds = query(session, "locate_part", "geometry-locate-bounds", **PART)
        assert not any(bounds["geometry_reads"][key] for key in COUNTERS)
        local = bounds["local_bounds_m"]
        source_bounds = calls[4]["result"]["bounds_m"]
        assert all(a <= b for a, b in zip(local["min"], source_bounds["min"]))
        assert all(a >= b for a, b in zip(local["max"], source_bounds["max"]))
        for side in ("min", "max"):
            expected_world = [v + d for v, d in zip(local[side], pose["translation_m"])]
            assert all(abs(a - b) < 1e-12 for a, b in zip(expected_world, bounds["world_bounds_m"][side]))
        extent = [list(local["min"]), list(local["max"])]
        extent[1][1] = extent[0][1] + 0.4
        coarse_depth = 3
        coarse = query(session, "local_coarse", "geometry-select-cells", selection=PART,
                       depth=coarse_depth, local_box_m=extent, slice_m=local_z, states=["mixed", "boundary"])
        fine = query(session, "local_fine", "geometry-select-cells", selection=coarse["selection"],
                     depth=6, slice_m=local_z, states=["boundary"])
        report["local_bounds_m"] = local
        report["source_import_bounds_m"] = source_bounds
        report["local_box_m"] = extent

    # Independent brute-force check: filter full-scene boundary leaves after enumeration.
    origin = all_cells["root_origin_m"]
    root_size = all_cells["root_size_m"]
    coarse_pitch = root_size / (1 << coarse_depth)
    coarse_span = [range(floor((lo - start) / coarse_pitch), ceil((hi - start) / coarse_pitch))
                   for lo, hi, start in zip(extent[0], extent[1], origin)]
    expected = set()
    expected_plane = set()
    for cell in all_cells["cells"]:
        depth, morton = cell["depth"], cell["morton"]
        assert depth >= coarse_depth, "this benchmark compares address identity for this stored mesh"
        ix, iy, iz = _decode_morton(morton, depth)
        pitch = root_size / (1 << depth)
        if not origin[2] + iz * pitch <= local_z < origin[2] + (iz + 1) * pitch:
            continue
        expected_plane.add((depth, morton, cell["state"]))
        ancestor = [value >> (depth - coarse_depth) for value in (ix, iy, iz)]
        if all(index in indices for index, indices in zip(ancestor, coarse_span)):
            expected.add((depth, morton, cell["state"]))
    actual = {(c["depth"], c["morton"], c["state"]) for c in fine["cells"]}
    assert expected_plane == {(c["depth"], c["morton"], c["state"]) for c in whole_plane["cells"]}
    assert actual == expected and actual
    steps = report["steps"]
    assert steps["section_only"]["visited_nodes"] < steps["whole_part_with_section"]["visited_nodes"]
    assert sum(steps[k]["visited_nodes"] for k in ("local_coarse", "local_fine")) < len(all_cells["cells"])
    report["boundary_cells_on_plane"] = len(expected_plane)
    report["matching_boundary_cells"] = len(actual)
    report["sorted_depth_morton_state_sha256"] = digest(actual)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
