"""Write the two official Q08 source-surface sweeps and their pure-cell controls."""

from contextlib import closing
import json
import math
from pathlib import Path

from shapely.affinity import rotate

from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.world import read_json
from .cell_door_rotation_trial import trial
from .contest_door_clearance import call
from .contest_door_sweep import measure, section_polygon


REPORT = Path(__file__).resolve().parents[2] / "outputs/task08-acceptance/report.json"


def event_brackets(session, layout):
    sweep = layout["sweep"]
    check = layout["independent_section_check"]
    if not check["boundary_angles_deg"]:
        assert not sweep["contact_intervals_deg"] and not sweep["overlap_intervals_deg"]
        return []
    contact, = sweep["contact_intervals_deg"]
    overlap, = sweep["overlap_intervals_deg"]
    assert contact["include_start"] and contact["include_end"]
    assert not overlap["include_start"] and not overlap["include_end"]
    door, _ = section_polygon(session, "room", "C011", check["height_m"])
    seat, _ = section_polygon(session, "chair", "C040", check["height_m"])
    inputs = layout["sweep_input"]
    results = []
    for key, analytic, states in zip(("start_deg", "end_deg"), check["boundary_angles_deg"],
                                     (("separated", "overlap"), ("overlap", "separated"))):
        lo, hi = math.floor(100 * analytic) / 100, math.ceil(100 * analytic) / 100
        assert lo < contact[key] < hi and contact[key] == overlap[key]
        assert round(lo, 1) == round(hi, 1)
        witnesses = []
        for angle, expected in zip((lo, hi), states):
            # The source file is already open. Positive opening is clockwise viewed from +Z.
            posed = rotate(door, inputs["reference_angle_deg"] - angle, origin=tuple(inputs["pivot_m"][:2]))
            area = posed.intersection(seat).area
            gap = posed.distance(seat)
            assert (gap > 1e-10 and area == 0) if expected == "separated" else area > 1e-13
            static = call(session, "motion-check-rotation", **{**inputs, "angle_range_deg": [angle, angle]})
            assert static["complete"] and bool(static["overlap_intervals_deg"]) == (expected == "overlap")
            assert bool(static["contact_intervals_deg"]) == (expected == "overlap")
            witnesses.append({"angle_deg": angle, "state": expected, "section_overlap_m2": area,
                              "section_gap_m": gap})
        results.append({"boundary": key, "bracket_deg": [lo, hi], "source_event_deg": contact[key],
                        "independent_section_event_deg": analytic, "display_deg": round(analytic, 1),
                        "endpoint_state": "boundary_contact_only", "bracket_witnesses": witnesses})
    return results


def main():
    report = {"task": "08", "unit": "metres and degrees", "domain_deg": [0, 90],
              "source_method": "Whole-domain source sweep and independent horizontal seat/leaf sections.",
              "axis_definition": "Vertical through the thickness midpoint of the leaf's short edge farthest from handle.",
              "closed_direction_world": [0, 1, 0], "source_layouts": {}}
    for moved in (False, True):
        with closing(Session(read_json(EMPTY_WORLD))) as session:
            call(session, "history_read")
            layout = measure(session, moved)
            brackets = event_brackets(session, layout)
            sweep = layout["sweep"]
            report["source_layouts"][layout["layout"]] = {
                "first_contact_display_deg": round(sweep["first_contact_deg"], 1) if brackets else None,
                "event_brackets": brackets,
                "isolated_contact_angles_deg": [event["start_deg"] for event in sweep["contact_intervals_deg"]
                                                if event["start_deg"] == event["end_deg"]],
                "boundary_only_angles_deg": [event["source_event_deg"] for event in brackets],
                "underlying_receipts": layout}
    cells = trial()
    report["cell_controls"] = cells
    # The source reference is shared by the two independent replay entry points.
    for key, layout in (("chair", "original"), ("near-door", "moved")):
        case = cells["cases"][key]
        sweep = report["source_layouts"][layout]["underlying_receipts"]["sweep"]
        for actual, reference in zip(case["reference_overlap_from_closed_deg"], sweep["overlap_intervals_deg"],
                                     strict=True):
            assert all(abs(actual[k] - reference[k]) < .001 for k in ("start_deg", "end_deg"))
        case["source_event_precision_from_pure_cells_deg"] = None if any(
            pair["unresolved_from_closed_deg"] for pair in case["pairs"]) else "all_angles_clear"
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    assert json.loads(REPORT.read_text(encoding="utf-8")) == report
    print(REPORT)


if __name__ == "__main__":
    main()
