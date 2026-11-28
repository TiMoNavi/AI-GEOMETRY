"""Locate one measured section in a bracket along a plane's unit normal."""

import math

from ...core.errors import WorldError
from ...core.validation import finite_number


def find_section(measure, origin, normal, offsets, target_area_m2, area_tolerance_m2, max_iterations):
    for name, vector in (("plane_point_m", origin), ("plane_normal", normal)):
        if not isinstance(vector, (tuple, list)) or len(vector) != 3 or not all(map(finite_number, vector)):
            raise WorldError(f"{name} must have three finite coordinates")
    if (not isinstance(offsets, (tuple, list)) or len(offsets) != 2 or not all(map(finite_number, offsets))
            or offsets[0] >= offsets[1]):
        raise WorldError("offset_range_m must contain two increasing finite distances")
    if not finite_number(target_area_m2) or target_area_m2 < 0:
        raise WorldError("target_area_m2 must be finite and non-negative")
    if not finite_number(area_tolerance_m2) or area_tolerance_m2 <= 0:
        raise WorldError("area_tolerance_m2 must be positive and finite")
    if type(max_iterations) is not int or not 1 <= max_iterations <= 64:
        raise WorldError("max_iterations must be an integer from 1 to 64")
    scale = max(map(abs, normal))
    if not scale:
        raise WorldError("plane_normal must be non-zero")
    scaled = [value / scale for value in normal]
    length = math.hypot(*scaled)
    direction = [value / length for value in scaled]
    samples = []
    result = {"target_area_m2": target_area_m2, "area_tolerance_m2": area_tolerance_m2,
              "plane_point_m": list(origin), "plane_normal": direction, "samples": samples,
              "offset_m": None, "section": None, "search_status": "undetermined"}

    def sample(offset):
        point = [a + offset * n for a, n in zip(origin, direction)]
        measured = measure(point)
        area = measured["section_area_m2"]
        samples.append({"offset_m": offset, "area_m2": area, "section_status": measured["stop_reason"]})
        if area is None:
            result.update(stop_reason="section_undetermined", section=measured)
            return None
        residual = area - target_area_m2
        if abs(residual) <= area_tolerance_m2:
            result.update(search_status="found", stop_reason="measured_area_within_tolerance",
                          offset_m=offset, area_residual_m2=residual, section=measured)
            return None
        return residual

    low, high = offsets
    left = sample(low)
    if left is None:
        return result
    right = sample(high)
    if right is None:
        return result
    if (left > 0) == (right > 0):
        return {**result, "stop_reason": "target_not_bracketed", "offset_range_m": [low, high]}

    for _ in range(max_iterations):
        mid = low * 0.5 + high * 0.5
        if mid == low or mid == high:
            return {**result, "stop_reason": "position_precision_limit", "offset_range_m": [low, high]}
        residual = sample(mid)
        if residual is None:
            return result
        if (left > 0) == (residual > 0):
            low = mid
        else:
            high = mid
    return {**result, "stop_reason": "iteration_budget_reached", "offset_range_m": [low, high]}
