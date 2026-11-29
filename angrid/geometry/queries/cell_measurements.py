"""Material bounds for a disjoint selection of stored, asset-local octree cells."""

from fractions import Fraction
from itertools import chain
import math

from ...core.errors import WorldError
from ...core.validation import finite_number
from ..assets.voxel_assets import _decode_morton
from .cell_slice import _area_interval, _outward, _slice_layer


def _planar_span(depth, morton, remaining_depth, u, v):
    """Encode a projected dyadic square as a range of finest quadtree indices."""
    prefix = 0
    for level in range(depth):
        octant = (morton >> (3 * level)) & 7
        quadrant = ((octant >> u) & 1) | (((octant >> v) & 1) << 1)
        prefix |= quadrant << (2 * level)
    length = 1 << (2 * remaining_depth)
    return prefix * length, (prefix + 1) * length


def _union_length(spans):
    """Quadrants may cover one another when projecting different heights."""
    end = 0
    total = 0
    for lower, upper in sorted(spans):
        if upper > end:
            total += upper - max(lower, end)
            end = upper
    return total


class _Cover:
    def __init__(self):
        self.volume = 0
        self.section_area = 0
        self.projected_spans = set()
        self.minimum = [math.inf] * 3
        self.maximum = [-math.inf] * 3

    def add(self, corner, width, projected_span, on_slice):
        self.volume += width ** 3
        self.projected_spans.add(projected_span)
        if on_slice:
            self.section_area += width ** 2
        for axis, lower in enumerate(corner):
            self.minimum[axis] = min(self.minimum[axis], lower)
            self.maximum[axis] = max(self.maximum[axis], lower + width)


def _interval(lower, upper):
    return [_outward(lower, -math.inf), _outward(upper, math.inf)]


def _support(inner, outer, origin, pitch, uv_axes):
    """For I ⊆ S ⊆ O, min(O) ≤ min(S) ≤ min(I) and max(I) ≤ max(S) ≤ max(O)."""
    if not inner.volume:
        return None, None
    support = {}
    centers = {}
    for index, axis in enumerate("xyz"):
        start = Fraction(origin[index])
        min_lo = start + outer.minimum[index] * pitch
        min_hi = start + inner.minimum[index] * pitch
        max_lo = start + inner.maximum[index] * pitch
        max_hi = start + outer.maximum[index] * pitch
        support[axis] = {"min": _interval(min_lo, min_hi), "max": _interval(max_lo, max_hi)}
        centers[axis] = _interval((min_lo + max_lo) / 2, (min_hi + max_hi) / 2)
    return support, [centers[axis] for axis in uv_axes]


def measure_pruned_section(tree, walk, *, events=None):
    """Accumulate intersected squares of a single-plane walk, including its unread frontier."""
    plane = walk["slice"]
    max_depth = tree["max_depth"]
    square_unit = (Fraction(tree["root_size_m"]) / (1 << max_depth)) ** 2
    lower = upper = 0
    for cell in chain(walk["cells"], walk["frontier"]):
        state = cell.get("state", "unread")
        square = 1 << (2 * (max_depth - cell["depth"]))
        inner = square if state == "solid" else 0
        outer = 0 if state == "empty" else square
        lower += inner
        upper += outer
        if events is not None:
            events.append({"action": "accumulate", "depth": cell["depth"], "morton": cell["morton"],
                           "state": state, "reason": "section_area",
                           "area_delta_m2": _area_interval(inner, outer, square_unit),
                           "area_total_m2": _area_interval(lower, upper, square_unit)})
    return {"section": {**plane, "area_interval_m2": _area_interval(lower, upper, square_unit)}}


def measure_selection(tree, walk, *, axis="z", slice_m=None, events=None):
    """Combine volume, projection, section and directional supports from one cell walk.

    The walk supplies a disjoint partition of its requested region. Solid leaves
    form the inner cover. Boundary, unknown, unexpanded and unread cells
    contribute only to the outer cover. Integer sums run on the finest lattice without
    allocating a grid. Only header values and cell addresses/states are used.
    """
    if axis not in ("x", "y", "z"):
        raise WorldError("cell projection requires a local x/y/z axis")
    if slice_m is not None and not finite_number(slice_m):
        raise WorldError("cell section requires a finite local plane position")
    normal = "xyz".index(axis)
    u, v = (index for index in range(3) if index != normal)
    uv_axes = ["xyz"[u], "xyz"[v]]
    max_depth = tree["max_depth"]
    layers = 1 << max_depth
    pitch = Fraction(tree["root_size_m"]) / layers
    layer = None
    if slice_m is not None:
        layer = _slice_layer(tree["origin_m"][normal], float(pitch), layers, slice_m)

    inner = _Cover()
    outer = _Cover()
    volume_unit = pitch ** 3
    leaves = ((cell, cell["state"], False) for cell in walk["cells"])
    pending = ((cell, "unknown", True) for cell in walk["frontier"])
    for cell, state, unread in chain(leaves, pending):
        depth, morton = cell["depth"], cell["morton"]
        before_lower, before_upper = inner.volume, outer.volume
        if state != "empty":
            if state not in ("solid", "boundary", "unknown", "mixed"):
                raise WorldError(f"unexpected selected cell state: {state}")
            remaining_depth = max_depth - depth
            width = 1 << remaining_depth
            corner = [value * width for value in _decode_morton(morton, depth)]
            span = _planar_span(depth, morton, remaining_depth, u, v)
            on_slice = layer is not None and corner[normal] <= layer < corner[normal] + width
            outer.add(corner, width, span, on_slice)
            if state == "solid":
                inner.add(corner, width, span, on_slice)
        if events is not None:
            if unread:
                reason = "unread_outer_only"
            elif state == "solid":
                reason = "inner_and_outer"
            elif state == "empty":
                reason = "empty_zero"
            else:
                reason = "outer_only"
            events.append({"action": "accumulate", "depth": depth, "morton": morton, "state": state, "reason": reason,
                           "volume_delta_m3": _interval((inner.volume - before_lower) * volume_unit,
                                                        (outer.volume - before_upper) * volume_unit),
                           "volume_total_m3": _interval(inner.volume * volume_unit, outer.volume * volume_unit)})

    support, center = _support(inner, outer, tree["origin_m"], pitch, uv_axes)
    area_unit = pitch ** 2
    projection = {
        "axis": axis, "uv_axes": uv_axes,
        "area_interval_m2": _interval(_union_length(inner.projected_spans) * area_unit,
                                      _union_length(outer.projected_spans) * area_unit),
        "bounds_center_uv_interval_m": center,
    }
    section = None
    if slice_m is not None:
        section = {
            "axis": axis, "position_m": slice_m,
            "area_interval_m2": _interval(inner.section_area * area_unit, outer.section_area * area_unit),
            "boundary_policy": "lower_inclusive_upper_exclusive_except_root_top",
        }
    return {
        "volume_interval_m3": _interval(inner.volume * volume_unit, outer.volume * volume_unit),
        "support_intervals_m": support, "projection": projection, "section": section,
    }
