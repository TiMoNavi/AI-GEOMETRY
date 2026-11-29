#!/usr/bin/env python
"""Check the room door's full 0–90 degree sweep against both chair states."""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

from shapely.geometry import Polygon, box


HINGE_X_M = 4.635
HINGE_Z_M = 1.49
LEAF_LENGTH_M = 0.88
LEAF_THICKNESS_M = 0.04
ANGLE_STEP_DEG = 0.05


def door_footprint(angle_degrees: float) -> Polygon:
    angle = math.radians(angle_degrees)
    long_axis = (math.sin(angle), -math.cos(angle))
    thickness_axis = (math.cos(angle), math.sin(angle))
    corners = []
    for distance, side in (
        (0.0, -1.0),
        (LEAF_LENGTH_M, -1.0),
        (LEAF_LENGTH_M, 1.0),
        (0.0, 1.0),
    ):
        x = HINGE_X_M + distance * long_axis[0] + side * LEAF_THICKNESS_M / 2 * thickness_axis[0]
        z = HINGE_Z_M + distance * long_axis[1] + side * LEAF_THICKNESS_M / 2 * thickness_axis[1]
        corners.append((x, z))
    return Polygon(corners)


def overlaps(angle_degrees: float, chair: Polygon) -> bool:
    return door_footprint(angle_degrees).intersects(chair)


def refine_boundary(low: float, high: float, chair: Polygon, low_overlaps: bool) -> float:
    for _ in range(60):
        midpoint = (low + high) / 2
        if overlaps(midpoint, chair) == low_overlaps:
            low = midpoint
        else:
            high = midpoint
    return (low + high) / 2


def sweep(chair: Polygon) -> dict[str, object]:
    sample_count = round(90.0 / ANGLE_STEP_DEG)
    angles = [index * ANGLE_STEP_DEG for index in range(sample_count + 1)]
    states = [overlaps(angle, chair) for angle in angles]
    if not any(states):
        return {"first_contact_deg": None, "overlap_interval_deg": None, "samples_checked": len(angles)}

    first_index = states.index(True)
    last_index = len(states) - 1 - states[::-1].index(True)
    first_contact = refine_boundary(
        angles[first_index - 1], angles[first_index], chair, low_overlaps=False
    )
    last_contact = refine_boundary(
        angles[last_index], angles[last_index + 1], chair, low_overlaps=True
    )
    return {
        "first_contact_deg": first_contact,
        "overlap_interval_deg": [first_contact, last_contact],
        "samples_checked": len(angles),
        "boundary_refinement": "60-step bisection on the first and last overlap brackets",
    }


def main() -> int:
    if len(sys.argv) != 2:
        raise SystemExit("usage: check_door_sweep.py OUTPUT_JSON")
    output = Path(sys.argv[1]).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)

    original_chair = box(5.07, 0.13, 5.53, 0.63)
    moved_chair = box(4.92, 0.80, 5.38, 1.30)
    original_nearest = math.hypot(5.07 - HINGE_X_M, HINGE_Z_M - 0.63)
    door_max_reach = math.hypot(LEAF_LENGTH_M, LEAF_THICKNESS_M / 2)
    handle_height = [0.965, 1.035]
    chair_max_height = 0.9

    report = {
        "method": "Swept 2D oriented rectangle intersection over 0–90 degrees in 0.05-degree increments, followed by bisection refinement at overlap boundaries.",
        "door": {
            "hinge_axis_xz_m": [HINGE_X_M, HINGE_Z_M],
            "leaf_length_m": LEAF_LENGTH_M,
            "leaf_thickness_m": LEAF_THICKNESS_M,
            "vertical_range_m": [0.01, 2.04],
            "handle_vertical_range_m": handle_height,
        },
        "state_1": {
            "chair_footprint_xz_m": [[5.07, 0.13], [5.53, 0.63]],
            **sweep(original_chair),
            "no_contact_bound_m": {
                "hinge_to_nearest_chair_point": original_nearest,
                "door_max_reach": door_max_reach,
                "clearance_lower_bound": original_nearest - door_max_reach,
            },
        },
        "state_2": {
            "chair_footprint_xz_m": [[4.92, 0.80], [5.38, 1.30]],
            **sweep(moved_chair),
        },
        "handle_result": {
            "chair_top_m": chair_max_height,
            "minimum_handle_vertical_clearance_m": handle_height[0] - chair_max_height,
            "handle_contact": False,
        },
        "reported_precision_deg": 0.1,
    }
    output.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
