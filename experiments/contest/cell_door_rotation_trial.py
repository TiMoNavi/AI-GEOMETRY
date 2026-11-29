"""Q08 cabinet-style hinge sweep using official C room parts and a mesh control.

Run python -m experiments.contest.cell_door_rotation_trial from the repository root.
The geometric survey determines the hinge and the file's opening angle. Voxel
queries then use the selected door leaf and handle together against each chair.
"""

from contextlib import closing
import json
from unittest.mock import patch

from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.world import read_json
from .cell_footprint_trial import load_parts, place
from .contest_door_clearance import C_NODES, call, chair_footprint, room_reference
from .contest_door_sweep import bounds, door_reference


def trial():
    with closing(Session(read_json(EMPTY_WORLD))) as session:
        load_parts(session, "room", C_NODES, .4)
        gate, front, floor = room_reference(session)
        hinge, reference, _, _, handle_bounds = door_reference(session, gate)
        # Both chair poses use the same Z placement. The handle stays above it
        # throughout this vertical-axis rotation, so any true overlap is the leaf.
        assert handle_bounds["min"][2] > bounds(session, "room", "C040")["max"][2]
        original, _, _ = chair_footprint(session, "room")
        load_parts(session, "door", ["C011", "C012"], .021)
        ref, shift = load_parts(session, "chair", ["C040"], .021)
        target = [gate[0][0] + .55, front + .95]
        place(session, "near-door", ref, [shift[0] + target[0] - original[0],
                                          shift[1] + target[1] - original[1], shift[2]])
        args = {"axis": [0, 0, -1], "pivot_m": [*hinge, floor], "moving": [
            {"entity_id": "door", "part_id": p} for p in ("C011", "C012")]}
        relative = [-reference, 90 - reference]
        cases = {}
        for entity in ("chair", "near-door"):
            obstacle = [{"entity_id": entity, "part_id": "C040"}]
            version = session.world["version"]
            with patch.object(session._store, "surface_bytes", side_effect=AssertionError("source triangle read")):
                voxels = call(session, "motion-check-cell-rotation", **args, obstacles=obstacle,
                              angle_range_deg=relative, max_nodes=65536, max_pairs=65536,
                              max_intervals=64, angular_tolerance_deg=1)
            control = call(session, "motion-check-rotation", **args, obstacles=obstacle, angle_range_deg=[0, 90],
                           reference_angle_deg=reference)
            assert control["complete"] and not control["unresolved_intervals_deg"]
            assert voxels["source_triangle_reads"] == 0 and session.world["version"] == version
            controls = control["overlap_intervals_deg"]
            assert voxels["status"] == ("blocked" if controls else "clear")
            pairs = []
            for pair in voxels["pairs"]:
                part = args["moving"][pair["moving_index"]]["part_id"]
                def from_closed(field):
                    return [[lo + reference, hi + reference] for lo, hi in pair[field]]
                witnesses = [w["angle_deg"] + reference for w in pair["overlap_witnesses"]]
                expected = controls if part == "C011" else []
                assert all(any(b["start_deg"] < angle < b["end_deg"] for b in expected) for angle in witnesses)
                assert all(hi <= b["start_deg"] or lo >= b["end_deg"]
                           for lo, hi in from_closed("clear_intervals_deg") for b in expected)
                assert all(any(b["start_deg"] < lo <= hi < b["end_deg"] for b in expected)
                           for lo, hi in from_closed("overlap_intervals_deg"))
                pairs.append({"part": part, "status": pair["status"], "pair_tests": pair["pair_tests"],
                              "radial_pruned_pairs": pair["radial_pruned_pairs"],
                              "stop_reason": pair["stop_reason"], "clear_from_closed_deg": from_closed("clear_intervals_deg"),
                              "overlap_from_closed_deg": from_closed("overlap_intervals_deg"),
                              "unresolved_from_closed_deg": from_closed("unresolved_intervals_deg"),
                              "overlap_samples_from_closed_deg": witnesses})
            cases[entity] = {"voxel_status": voxels["status"], "pairs": pairs,
                             "node_reads_by_part": {item["selection"]["part_id"]: item["traversal"]["node_reads"]
                                                    for item in [*voxels["moving"], *voxels["obstacles"]]},
                             "reference_first_contact_deg": control["first_contact_deg"],
                             "reference_overlap_from_closed_deg": controls}
        return {"pitch_m": .021, "pivot_world_m": args["pivot_m"], "axis": args["axis"],
                "stored_opening_angle_deg": reference, "relative_query_deg": relative,
                "source_triangle_reads_during_cell_sweep": 0, "cases": cases}


if __name__ == "__main__":
    print(json.dumps(trial(), indent=2, allow_nan=False))
