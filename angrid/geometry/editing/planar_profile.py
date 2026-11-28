"""Derive dimensioned analytic profiles from a simple outline in plane metres."""

import math

from shapely.geometry import Polygon

from ...core.errors import WorldError
from ...core.validation import finite_number


def _point(value):
    if (not isinstance(value, (tuple, list)) or len(value) != 2
            or not all(finite_number(number) for number in value)):
        raise WorldError("expected a pair of finite planar coordinates in metres")
    return tuple(value)


def derive_equal_area_profile(outline_uv_m, target_shape, center_uv_m=None):
    """Use the filled area of a single simple ring, including a concave ring."""
    if (not isinstance(outline_uv_m, (list, tuple)) or
            not 3 <= len(outline_uv_m) <= 65536):
        raise WorldError("outline_uv_m requires 3 to 65536 points in perimeter order")
    points = [_point(point) for point in outline_uv_m]
    if target_shape not in ("circle", "square"):
        raise WorldError("target_shape must be circle or square")
    u0, v0 = points[0]
    local = [(u - u0, v - v0) for u, v in points]
    if not all(math.isfinite(value) for point in local for value in point):
        raise WorldError("outline extent is too large for finite coordinates")
    polygon = Polygon(local)
    area = polygon.area
    if not math.isfinite(area) or area <= 0 or not polygon.is_valid:
        raise WorldError("outline must enclose one non-self-intersecting finite positive area")
    centroid = polygon.centroid
    source_center = [u0 + centroid.x, v0 + centroid.y]
    if not all(map(math.isfinite, source_center)):
        raise WorldError("outline centroid exceeds the supported numeric range")
    target_center = list(_point(center_uv_m)) if center_uv_m is not None else source_center
    profile = {"shape": target_shape, "center_uv_m": target_center}
    if target_shape == "circle":
        profile["radius_m"] = math.sqrt(area) / math.sqrt(math.pi)
    else:
        profile.update(side_m=math.sqrt(area), aligned_to="input_uv_axes")
    return {"coordinate_space": "input_uv", "source_area_m2": area,
            "source_centroid_uv_m": source_center, "analytic_profile": profile}
