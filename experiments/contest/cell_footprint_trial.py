"""Compare official room placements using cell footprints and independent mesh measurements.

Run from the repository root with python -m experiments.contest.cell_footprint_trial.
The room survey supplies the door segment and placement datums before the cell queries.
"""

from contextlib import closing
import json
from unittest.mock import patch

from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.world import read_json
from .contest_door_clearance import SOURCE, call, chair_footprint, room_reference


def place(session, entity, ref, shift):
    call(session, "instantiate_geometry_asset", base_version=session.world["version"],
         entity_id=entity, asset_ref=ref, translation_m=shift)


def load_parts(session, entity, parts, pitch):
    asset = call(session, "import_model", source_path=SOURCE, part_ids=parts, voxel_size_m=pitch)
    matrix = asset["source"]["source_to_asset"]
    shift = [-matrix[i] for i in (3, 7, 11)]
    place(session, entity, asset["asset_ref"], shift)
    return asset["asset_ref"], shift


def compare(session, chair, floor, gate):
    with patch.object(session._store, "surface_bytes", side_effect=AssertionError("cell query read source mesh")):
        coverage = call(session, "geometry-compare-cell-footprints", subject=chair, container=floor,
                        axis="z", max_nodes=65536)
        distance = call(session, "geometry-measure-cell-footprint-distance", selection=chair,
                        segment_uv_m=gate, axis="z", threshold_m=1, max_nodes=65536)
    source = call(session, "geometry-query-projection-containment", entity_id=chair["entity_id"], part_ids=["C040"],
                  container_entity_id=floor["entity_id"], container_part_ids=["C001"], plane_normal=[0, 0, 1])
    rim = call(session, "geometry-measure-projection-distance", entity_id=chair["entity_id"], part_id="C040",
               gate_segment_m=gate, projection_target="boundary", threshold_m=1)
    lo, hi = coverage["outside_area_interval_m2"]
    assert lo <= source["outside_area_m2"] <= hi
    lo, hi = distance["distance_interval_m"]
    assert lo <= rim["distance_interval_m"][0] <= rim["distance_interval_m"][1] <= hi
    return {"voxel_outside_area_m2": coverage["outside_area_interval_m2"], "containment": coverage["status"],
            "outside_witness_world_xy_m": coverage["outside_witness_uv_m"],
            "voxel_edge_distance_m": distance["distance_interval_m"], "threshold_status": distance["threshold_status"],
            "reference_outside_area_m2": source["outside_area_m2"], "reference_edge_distance_m": rim["distance_interval_m"],
            "footprint_reads": [coverage[key]["traversal"]["node_reads"] for key in ("subject", "container")],
            "distance_reads": distance["traversal"]["node_reads"], "version": distance["world_version"]}


def trial():
    with closing(Session(read_json(EMPTY_WORLD))) as session:
        load_parts(session, "room", ["C001", "C002", "C003"], .4)
        gate, front_y, _ = room_reference(session)
        load_parts(session, "floor", ["C001"], .05)
        ref, shift = load_parts(session, "chair", ["C040"], .021)
        center, _, _ = chair_footprint(session, "chair")
        floor = {"entity_id": "floor", "part_id": "C001"}
        cases = {"original": [0, 0], "outside_control": [-.8, 0]}
        for i, (x, y) in enumerate(((.70, 1.62), (1.60, 1.62), (1.20, 2.40)), start=1):
            cases[f"position_{i}"] = [gate[0][0] + x - center[0], front_y + y - center[1]]
        results = {}
        for name, (dx, dy) in cases.items():
            entity = "chair"
            if name != "original":
                entity = name
                place(session, entity, ref, [shift[0] + dx, shift[1] + dy, shift[2]])
            results[name] = {"delta_xy_m": [dx, dy], **compare(session, {"entity_id": entity, "part_id": "C040"},
                                                              floor, gate)}
        return {"source": SOURCE, "pitch_m": {"chair": .021, "floor": .05}, "gate_world_xy_m": gate,
                "source_placement_center_xy_m": center, "cases": results}


if __name__ == "__main__":
    print(json.dumps(trial(), indent=2))
