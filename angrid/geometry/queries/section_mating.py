"""Fit planar rigid poses and check whole material contours against socket contours."""

from shapely import affinity
from shapely.geometry import Polygon

from ...core.errors import WorldError
from ...core.validation import finite_number
from ..editing.planar_registration import match_planar_landmarks


def match_section_contours(moving, fixed, rms_tolerance_m, min_clearance_m, permutation_budget):
    if not finite_number(min_clearance_m) or min_clearance_m < 0:
        raise WorldError("min_clearance_m must be finite and nonnegative")
    result = {"geometry_basis": "indexed_horizontal_section_polygons", "status": "unresolved",
              "scope": "centroid least-squares pose per correspondence at the two measured sections",
              "min_clearance_m": min_clearance_m}
    if not all(section["complete_for_section"] for section in (moving, fixed)):
        return {**result, "stop_reason": "incomplete_section"}
    if any(c["nesting_depth"] != 0 for c in moving["contours"]) or any(
            c["nesting_depth"] not in (0, 1) for c in fixed["contours"]):
        return {**result, "stop_reason": "nested_material_islands_or_hollow_pins"}

    def polygons(contours, depth):
        return [(c["contour_id"], Polygon([p[:2] for p in c["points_m"]]))
                for c in contours if c["nesting_depth"] == depth]

    pins = polygons(moving["contours"], 0)
    holes = polygons(fixed["contours"], 1)
    if len(pins) != len(holes) or not 2 <= len(pins) <= 8:
        return {**result, "stop_reason": "expected_two_to_eight_equal_feature_counts",
                "moving_count": len(pins), "socket_count": len(holes)}
    if any(not p.is_valid or p.area <= 0 for _, p in pins + holes):
        return {**result, "stop_reason": "invalid_contour"}

    def check_whole_contours(candidate):
        if not candidate["rotation_determined"]:
            return None
        pairs = []
        for (pin_id, pin), target_index in zip(pins, candidate["target_indices"]):
            hole_id, hole = holes[target_index]
            placed = affinity.rotate(pin, candidate["rotation_deg"], origin=candidate["pivot_xy_m"])
            placed = affinity.translate(placed, *candidate["pivot_delta_xy_m"])
            if not hole.covers(placed):
                return None
            clearance = hole.boundary.distance(placed.boundary)
            if clearance < min_clearance_m:
                return None
            pairs.append({"moving_contour_id": pin_id, "socket_contour_id": hole_id, "clearance_m": clearance,
                          "moving_area_m2": pin.area, "socket_area_m2": hole.area})
        return {**candidate, "pairs": pairs}

    centers = [[list(p.centroid.coords[0]) for _, p in rows] for rows in (pins, holes)]
    fit = match_planar_landmarks(*centers, rms_tolerance_m, permutation_budget,
                                 evaluate_candidate=check_whole_contours)
    return {**result, **fit, "status": "matched" if fit["accepted_count"] else "unresolved",
            "stop_reason": "correspondences_exhausted" if fit["search_complete"] else "permutation_budget_reached"}
