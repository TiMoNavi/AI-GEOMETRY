"""Exercise the cell evidence tools on the official GLB, using known part and region IDs.

Run from the project root with python -m experiments.contest.cell_evidence_trial.
Source bounds place the five sphere instances. All measurements after setup read
stored occupancy only. Positions of chair sections are in the imported asset frame.
"""

import argparse
from collections import Counter
from contextlib import closing
import json
import math
from unittest.mock import patch

from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.world import read_json
from .cell_footprint_trial import load_parts, place
from .contest_door_clearance import SOURCE, call


OFFSETS_M = [0, .25, .75, 2.25, 2.75]
MAX_NODES = 65536


def prepare_spheres(session):
    ref, translation = load_parts(session, "original_sphere", ["A001"], .125)
    load_parts(session, "cube", ["A002"], .125)

    def center(entity, part):
        bounds = call(session, "query_entity_bounds", entity_id=entity, part_id=part)["source_geometry_bounds_world_m"]
        return [(lo + hi) / 2 for lo, hi in zip(bounds["min"], bounds["max"])]

    a, b = center("original_sphere", "A001"), center("cube", "A002")
    for i, offset in enumerate(OFFSETS_M):
        shift = [p + y - x for p, x, y in zip(translation, a, b)]
        shift[0] += offset
        place(session, f"sphere_{i}", ref, shift)


def cell_query(session, tool, **args):
    result = call(session, tool, max_nodes=MAX_NODES, **args)
    assert result["source_triangle_reads"] == 0 and result["geometry_basis"] == "stored_octree_cells"
    return result


def material_comparison(session, left, right):
    result = cell_query(session, "geometry-compare-cell-material", left=left, right=right, max_pairs=65536)
    return {"node_reads": {side: result[side]["traversal"]["node_reads"] for side in ("left", "right")},
            **{k: result[k] for k in ("status", "overlap_volume_interval_m3", "a_minus_b_volume_interval_m3",
                                      "intersection_dimension_interval", "pair_tests", "recheck_pair_count", "stop_reason")}}


def sphere_cases(session):
    cases = []
    for i, offset in enumerate(OFFSETS_M):
        result = material_comparison(session, {"entity_id": f"sphere_{i}", "part_id": "A001"},
                                     {"entity_id": "cube", "part_id": "A002"})
        cases.append({"offset_m": offset, **result})
    assert [r["status"] for r in cases] == ["positive_volume_overlap"] * 3 + ["unresolved", "separated"]
    assert cases[0]["a_minus_b_volume_interval_m3"] == [0, 0]
    low, high = cases[1]["a_minus_b_volume_interval_m3"]
    assert low == 0 < high
    assert cases[2]["a_minus_b_volume_interval_m3"][0] > 0
    assert cases[3]["intersection_dimension_interval"] == [-1, 3]
    assert cases[4]["overlap_volume_interval_m3"] == [0, 0]
    return cases


def chair_contacts(session):
    chair = {"entity_id": "contact_chair", "part_id": "C040"}
    floor = material_comparison(session, chair, {"entity_id": "floor", "part_id": "C001"})
    door = material_comparison(session, chair, {"entity_id": "door", "part_id": "C011"})
    assert floor["status"] == "unresolved" and floor["intersection_dimension_interval"] == [-1, 3]
    lower, upper = floor["overlap_volume_interval_m3"]
    assert lower == 0 < upper <= .000658 and floor["recheck_pair_count"] > 0
    assert door["status"] == "separated" and door["overlap_volume_interval_m3"] == [0, 0]
    return {"chair_floor": floor, "chair_door": door}


def wall_regions(session):
    samples = []
    for morton in (100, 37, 64):
        region = {"depth": 4, "morton": morton}
        result = cell_query(session, "geometry-check-cell-passage", selection={"entity_id": "wall", "part_id": "C003"},
                            axis="y", region=region, max_contacts=100000)
        samples.append({"region": region, "status": result["status"], "stop_reason": result["stop_reason"],
                        "witness_kind": result["witness_kind"], "path_length": len(result["witness_path"]),
                        "node_reads": result["traversal"]["node_reads"],
                        "recheck_region_count": len(result["recheck_regions"]), "contact_tests": result["contact_tests"]})
    assert [r["status"] for r in samples] == ["through", "blocked", "unresolved"]
    assert samples[0]["witness_kind"] == "confirmed_empty"
    assert samples[2]["recheck_region_count"] > 0
    return samples


def chair_cover_sections(session, state, positions):
    result = cell_query(session, "geometry-track-cell-layers", selection={"entity_id": "chair", "part_id": "C040"},
                        axis="z", state=state, positions_m=positions, max_contacts=100000)
    counts = [layer["component_count"] for layer in result["layers"]]
    assert counts == [4, 4, 4, 1, 2]
    assert result["associations_complete_for_cover"]
    transitions = [{"from_layer": t["from_layer"], "to_layer": t["to_layer"],
                    "links_by_evidence": dict(Counter(link["evidence"] for link in t["links"])),
                    "merges": t["merge_candidates"], "splits": t["split_candidates"]}
                   for t in result["transitions"]]
    assert len(transitions[2]["merges"]) == 1 and len(transitions[3]["splits"]) == 1
    return {"component_counts": counts, "status": result["status"], "node_reads": result["traversal"]["node_reads"],
            "transitions": transitions, "associations_complete_for_cover": result["associations_complete_for_cover"],
            "stop_reason": result["stop_reason"], "contact_tests": result["contact_tests"]}


def chair_sections(session):
    positions = [.12, .24, .36, .44, .54]
    return {"positions_local_z_m": positions,
            **{state: chair_cover_sections(session, state, positions) for state in ("solid", "possible_material")}}


def cube_face_angle(session):
    cube = {"entity_id": "datum_cube", "part_id": "A002"}
    measured = cell_query(session, "geometry-measure-cells", selection=cube)
    reads = {"measure_support": measured["traversal"]["node_reads"]}
    faces = []
    for axis in ("x", "z"):
        low, high = measured["support_intervals_m"][axis]["min"]
        face = cell_query(session, "geometry-select-cells", selection=cube, depth=17, states=["boundary"],
                          slice_axis=axis, slice_m=(low + high) / 2)
        assert face["traversal"]["complete"] and face["cells"]
        faces.append(face["selection"])
        reads[f"select_{axis}"] = face["traversal"]["node_reads"]
    result = cell_query(session, "geometry-measure-cell-datum-angle", left=faces[0], right=faces[1])
    assert result["status"] == "model_conditional" and result["source_geometry_certified"] is False
    assert math.isclose(result["nominal_angle_deg"], 90, abs_tol=1e-8)
    low, high = result["conditional_angle_interval_deg"]
    assert low <= 90 <= high
    reads.update({f"fit_{side}": result[side]["traversal"]["node_reads"] for side in ("left", "right")})
    return {"faces": ["min_x", "min_z"], "boundary_cell_counts": [len(face["regions"]) for face in faces],
            "direction_error_upper_deg": [result[side]["direction_error_upper_deg"] for side in ("left", "right")],
            "node_reads": reads,
            **{k: result[k] for k in ("status", "nominal_angle_deg", "conditional_angle_interval_deg",
                                      "source_geometry_certified")}}


def trial():
    with closing(Session(read_json(EMPTY_WORLD))) as session:
        prepare_spheres(session)
        load_parts(session, "wall", ["C003"], .0625)
        load_parts(session, "chair", ["C040"], .02)
        load_parts(session, "datum_cube", ["A002"], .0625)
        load_parts(session, "contact_chair", ["C040"], .021)
        load_parts(session, "floor", ["C001"], .05)
        load_parts(session, "door", ["C011"], .021)
        with patch.object(session._store, "surface_bytes", side_effect=AssertionError("measurement read source mesh")):
            return {"source": SOURCE, "source_triangle_reads_during_measurements": 0,
                    "requested_pitch_m": {"sphere_and_cube": .125, "wall": .0625, "chair": .02,
                                          "datum_cube": .0625, "contact_chair": .021, "floor": .05, "door": .021},
                    "sphere_cube_cases": sphere_cases(session), "wall_passages": wall_regions(session),
                    "chair_sections": chair_sections(session), "chair_contacts": chair_contacts(session),
                    "cube_angle": cube_face_angle(session)}


def read_cost_trial():
    """Compare actual index I/O, a source-mesh measurement, and its cached repeat."""
    with closing(Session(read_json(EMPTY_WORLD))) as session:
        load_parts(session, "cube", ["A002"], .25)
        selection = {"entity_id": "cube", "part_id": "A002"}
        volume = call(session, "geometry-measure-cells", selection=selection)
        area = call(session, "geometry-measure-surface-area", **selection)
        cached = call(session, "geometry-measure-surface-area", **selection)
        records = {name: {"geometry_basis": result["geometry_basis"], "reads": result["geometry_reads"]}
                   for name, result in (("voxel", volume), ("source_area", area), ("cached_area", cached))}
        assert records["voxel"]["reads"]["source_blob_reads"] == 0
        assert records["voxel"]["reads"]["indexed_node_lookups"] > 0
        assert records["source_area"]["reads"]["source_mesh_faces_loaded"] == 12
        assert records["cached_area"]["reads"]["surface_area_cache_hit"]
        assert records["cached_area"]["geometry_basis"] == records["source_area"]["geometry_basis"]
        return records


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--read-cost", action="store_true", help="measure voxel and source read receipts on A002")
    args = parser.parse_args()
    print(json.dumps(read_cost_trial() if args.read_cost else trial(), indent=2))
