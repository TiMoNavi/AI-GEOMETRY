"""Axis-aligned section area from occupancy alone, in a part's local frame."""

from fractions import Fraction
from functools import partial
import math

from ..assets.adaptive import _manifest_node
from ..assets.voxel_assets import _cell_bounds
from ...core.errors import WorldError
from ...core.validation import finite_number


def _slice_layer(origin, pitch, layers, plane):
    """Assign a plane on a shared face to one layer, including the root's top."""
    if plane < origin or plane > origin + layers * pitch:
        return None
    lo, hi = 0, layers
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if origin + mid * pitch <= plane:
            lo = mid
        else:
            hi = mid
    return lo


def _outward(value, direction):
    rounded = float(value)
    if (direction < 0 and rounded > value) or (direction > 0 and rounded < value):
        return math.nextafter(rounded, direction)
    return rounded


def _area_interval(lower, upper, unit):
    return [_outward(lower * unit, -math.inf), _outward(upper * unit, math.inf)]


def _walk_cells(tree, axis_index, read_node, *, layer, exhaustive):
    """Traverse stored branches and their implicit leaves. Skip reads for pruned cubes."""
    if read_node is None:
        read_node = partial(_manifest_node, tree["nodes"])
    layers = 1 << tree["max_depth"]
    stack = [(0, 0, True, 0)]
    while stack:
        depth, morton, stored, first = stack.pop()
        width = layers >> depth
        on_slice = layer is not None and first <= layer < first + width
        state = "unread"
        if on_slice or exhaustive:
            if stored:
                node = read_node(depth, morton)
                if node is None:
                    raise WorldError("section query encountered a missing stored cell")
                state = node.get("state", "branch")
            else:
                state = tree["default_leaf_state"]
            if state == "branch":
                mask = node["child_mask"]
                for octant in range(7, -1, -1):
                    child_first = first + ((octant >> axis_index) & 1) * (width // 2)
                    stack.append((depth + 1, morton * 8 + octant, bool(mask & (1 << octant)), child_first))
            elif state not in ("solid", "boundary", "unknown", "empty"):
                raise WorldError(f"unsupported occupancy state: {state}")
        yield depth, morton, stored, first, width, on_slice, state


def slice_area_profile(tree, axis, *, read_node=None):
    """Compute the interval at every finest layer with two range updates per bound per leaf."""
    if axis not in ("x", "y", "z"):
        raise WorldError("an area profile requires an x/y/z axis")
    layers = 1 << tree["max_depth"]
    lower_delta = [0] * (layers + 1)
    upper_delta = [0] * (layers + 1)
    visited = reads = 0
    walk = _walk_cells(tree, "xyz".index(axis), read_node, layer=None, exhaustive=True)
    for _, _, stored, first, width, _, state in walk:
        visited += 1
        reads += stored
        if state in ("empty", "branch"):
            continue
        cells = width * width
        last = first + width
        upper_delta[first] += cells
        upper_delta[last] -= cells
        if state == "solid":
            lower_delta[first] += cells
            lower_delta[last] -= cells
    area_unit = Fraction(tree["root_size_m"] / layers) ** 2
    intervals = []
    lower = upper = 0
    for index in range(layers):
        lower += lower_delta[index]
        upper += upper_delta[index]
        intervals.append(_area_interval(lower, upper, area_unit))
    return {"axis": axis, "area_intervals_m2": intervals, "visited_cells": visited,
            "stored_node_reads": reads}


def slice_cells(tree, axis, plane_m, *, record=None, exhaustive=False, read_node=None,
                target_area_m2=None):
    """Bound planar area using a valid octree header and addressable cell records.

    Solid squares contribute to both bounds, boundary/unknown squares only to
    the upper bound. Outside the root the tree has no material. This bounds the
    source solid when its importer provides a conservative cell cover.
    An optional recorder receives each decision from this same traversal.
    Exhaustive mode visits every branch of the same compressed tree as a control.
    """
    if axis not in ("x", "y", "z") or not finite_number(plane_m):
        raise WorldError("an axis-aligned section requires x/y/z and a finite plane position")
    if target_area_m2 is not None and (not finite_number(target_area_m2) or target_area_m2 < 0):
        raise WorldError("target_area_m2 must be non-negative and finite")
    axis_index = "xyz".index(axis)
    max_depth = tree["max_depth"]
    layers = 1 << max_depth
    pitch = math.ldexp(tree["root_size_m"], -max_depth)
    layer = _slice_layer(tree["origin_m"][axis_index], pitch, layers, plane_m)
    # Count exact, integer multiples of a finest square to avoid accumulating
    # rounding errors or crossing an equality threshold at a different depth.
    area_unit = Fraction(pitch) ** 2
    target_units = None if target_area_m2 is None else Fraction(target_area_m2) / area_unit
    lower = possible = 0
    pending = layers * layers if layer is not None else 0
    visited = reads = pruned = 0

    stop = "frontier_exhausted"
    walk = _walk_cells(tree, axis_index, read_node, layer=layer, exhaustive=exhaustive)
    for depth, morton, stored, _, width, on_slice, state in walk:
        visited += 1
        reads += stored and state != "unread"

        if state == "branch":
            op = "expand"
        elif not on_slice:
            op = "prune"
            pruned += 1
        else:
            cells = width * width
            pending -= cells
            if state == "solid":
                lower += cells
                possible += cells
                op = "solid"
            elif state in ("boundary", "unknown"):
                possible += cells
                op = "uncertain"
            else:
                op = "empty"

        if record is not None:
            record({"op": op, "state": state, "depth": depth, "morton": morton,
                    "stored": stored, "on_slice": on_slice,
                    "origin_m": list(_cell_bounds(tree, depth, morton)[0]),
                    "size_m": width * pitch, "area_interval_m2": _area_interval(lower, possible, area_unit),
                    "global_area_interval_m2": _area_interval(lower, possible + pending, area_unit)})
        if target_units is not None and (target_units < lower or target_units > possible + pending):
            stop = "target_excluded"
            break

    status = None
    if target_units is not None:
        if possible + pending < target_units:
            status = "below"
        elif lower > target_units:
            status = "above"
        else:
            status = "possible"
    return {"axis": axis, "plane_m": plane_m, "area_interval_m2": _area_interval(lower, possible + pending, area_unit),
            "visited_cells": visited, "stored_node_reads": reads, "pruned_cells": pruned,
            "boundary_policy": "lower_inclusive_upper_exclusive_except_root_top",
            "stop_reason": stop, "target_status": status}
