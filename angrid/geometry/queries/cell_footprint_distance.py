"""World-plane distance from a segment to the boundary of a voxel footprint."""

from collections import defaultdict
from fractions import Fraction

from ...core.errors import WorldError
from ...core.validation import finite_number
from .cell_projection import project_material_rectangles, projection_frame
from .projected_distance import _point2, _segment_rectangle_lower_squared
from .queries import distance_interval


def _boundary_edges(rectangles, root_corner, root_width):
    """Expose the sides of maximal dyadic squares, cancelling shared intervals."""
    lines = defaultdict(lambda: defaultdict(int))
    for x, y, right, top in rectangles:
        width = right - x
        # Different heights can project a smaller square inside a larger one.
        # All projected squares use the same dyadic lattice, even after reflection.
        parent = width * 2
        while parent <= root_width:
            px = x - (x - root_corner[0]) % parent
            py = y - (y - root_corner[1]) % parent
            if (px, py, px + parent, py + parent) in rectangles:
                break
            parent *= 2
        else:
            for vertical, at, start, end, sign in (
                (True, x, y, top, 1), (True, right, y, top, -1),
                (False, y, x, right, 1), (False, top, x, right, -1),
            ):
                events = lines[vertical, at]
                events[start] += sign
                events[end] -= sign

    for (vertical, at), events in lines.items():
        total = 0
        for position, delta in sorted(events.items()):
            updated = total + delta
            if not total and updated:
                start = position
            elif total and not updated:
                if vertical:
                    yield (at, start), (at, position)
                else:
                    yield (start, at), (position, at)
            total = updated


def _cover_distances(rectangles, gate, root_corner, root_width):
    """Squared distances to a nonempty closed cover and to its closed complement."""
    boundary = min(_segment_rectangle_lower_squared(gate, low, high)
                   for low, high in _boundary_edges(rectangles, root_corner, root_width))
    if boundary == 0:
        return 0, 0
    # A connected segment disjoint from the boundary stays entirely on one side.
    u, v = gate[0]
    inside = any(x <= u <= right and y <= v <= top for x, y, right, top in rectangles)
    return (0, boundary) if inside else (boundary, 0)


def measure_footprint_boundary_distance(tree, walk, pose, *, axis="z", segment_uv_m, threshold_m=None):
    """Enclose the minimum distance to the complete projected material boundary.

    For a connected segment, distance to a boundary equals the maximum of
    its distances to the closed material and the closure of the complement.
    These two terms are monotone in opposite directions as the material grows
    from the inner cover to the outer cover. This also bounds holes and seams.
    """
    if axis not in ("x", "y", "z"):
        raise WorldError("footprint distance requires a world x/y/z projection axis")
    if not isinstance(segment_uv_m, (list, tuple)) or len(segment_uv_m) != 2:
        raise WorldError("segment_uv_m requires two world-plane endpoints")
    gate = tuple(_point2(point, "segment_uv_m") for point in segment_uv_m)
    if threshold_m is not None and (not finite_number(threshold_m) or threshold_m < 0):
        raise WorldError("threshold_m must be a finite non-negative distance")

    axes = [i for i, name in enumerate("xyz") if name != axis]
    frame = projection_frame(tree, pose, axes)
    mapping, origins, pitch = frame
    scale = max(value.denominator for value in (*origins, pitch))
    root_width = int(Fraction(tree["root_size_m"]) * scale)
    root_corner = [int(start * scale) - (root_width if sign < 0 else 0)
                   for start, (_, sign) in zip(origins, mapping)]
    gate = tuple(tuple(value * scale for value in point) for point in gate)
    inner, outer = project_material_rectangles(tree, walk, frame, scale)
    result = {
        "axis": axis, "uv_axes": ["xyz"[i] for i in axes], "coordinate_space": "world",
        "distance_kind": "footprint_boundary_to_segment", "distance_interval_m": None,
        "segment_source": "caller_supplied_coordinates", "segment_feature_identity_verified": False,
        "segment_uv_m": [list(p) for p in segment_uv_m], "threshold_m": threshold_m,
        "threshold_status": None if threshold_m is None else "unresolved",
        "projected_rectangle_counts": {"inner": len(inner), "outer": len(outer)},
    }
    if not outer:
        return dict(result, stop_reason="empty_material_cover")
    to_outer, to_outer_complement = _cover_distances(outer, gate, root_corner, root_width)
    upper = None
    lower = to_outer
    if inner:
        if inner == outer:
            to_inner, to_inner_complement = to_outer, to_outer_complement
        else:
            to_inner, to_inner_complement = _cover_distances(inner, gate, root_corner, root_width)
        lower = max(to_outer, to_inner_complement)
        upper = max(to_inner, to_outer_complement)

    # Keep squared values exact through the threshold comparison.
    if threshold_m is not None and inner:
        threshold_sq = (Fraction(threshold_m) * scale) ** 2
        if lower >= threshold_sq:
            result["threshold_status"] = "pass"
        elif upper is not None and upper < threshold_sq:
            result["threshold_status"] = "fail"
    result["distance_interval_m"] = [
        distance_interval(Fraction(lower, scale * scale))[0],
        None if upper is None else distance_interval(Fraction(upper, scale * scale))[1],
    ]
    if not inner:
        result["stop_reason"] = "no_solid_witness"
    elif lower == upper:
        result["stop_reason"] = "bounds_met"
    elif walk["frontier"]:
        result["stop_reason"] = "selection_budget_reached"
    else:
        result["stop_reason"] = "occupancy_resolution_limit"
    return result
