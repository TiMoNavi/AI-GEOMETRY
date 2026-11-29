"""Locate all axial section bands whose material-area bounds contain a target."""

from collections import defaultdict
from fractions import Fraction
from heapq import nsmallest
from itertools import chain, pairwise

from ...core.errors import WorldError
from ...core.validation import finite_number
from ..assets.voxel_assets import _cell_bounds, _decode_morton
from .cell_selection import validate_position_range
from .cell_slice import _area_interval, _slice_layer


def _area_events(tree, walk, normal):
    """Add each cell's square exactly once across the layers it intersects."""
    events = defaultdict(lambda: [0, 0])
    for cell in chain(walk["cells"], walk["frontier"]):
        state = cell.get("state", "unknown")
        if state == "empty":
            continue
        if state not in ("solid", "boundary", "unknown", "mixed"):
            raise WorldError(f"unexpected selected cell state: {state}")
        depth = cell["depth"]
        width = 1 << (tree["max_depth"] - depth)
        first = _decode_morton(cell["morton"], depth)[normal] * width
        square = width * width
        for edge, delta in ((first, square), (first + width, -square)):
            if state == "solid":
                events[edge][0] += delta
            events[edge][1] += delta
    return events


def _priority_recheck(tree, walk, normal, bands):
    possible = [band for band in bands if band["status"] == "possible"]
    if not possible:
        return None
    def uncertainty(band):
        a, b = band["area_interval_m2"]
        lo, hi = band["position_range_m"]
        return b - a, hi - lo
    selected = max(possible, key=uncertainty)
    layers = 1 << tree["max_depth"]
    pitch = tree["root_size_m"] / layers
    layer = _slice_layer(tree["origin_m"][normal], pitch, layers, selected["sample_position_m"])
    candidates = []
    for cell in chain(walk["frontier"], walk["cells"]):
        state = cell.get("state", "unread")
        if state in ("empty", "solid"):
            continue
        depth, morton = cell["depth"], cell["morton"]
        width = 1 << (tree["max_depth"] - depth)
        first = _decode_morton(morton, depth)[normal] * width
        if layer is not None and first <= layer < first + width:
            candidates.append((depth, morton, state))
    areas = []
    for depth, morton, state in nsmallest(8, candidates):
        area = (Fraction(tree["root_size_m"]) / (1 << depth)) ** 2
        areas.append({"depth": depth, "morton": morton, "state": state,
                      "area_uncertainty_upper_m2": _area_interval(0, 1, area)[1],
                      "region_m": [list(row) for row in _cell_bounds(tree, depth, morton)]})
    return {"priority": "widest_area_interval_then_widest_height_band",
            "position_range_m": selected["position_range_m"], "sample_position_m": selected["sample_position_m"],
            "area_interval_m2": selected["area_interval_m2"], "candidate_cell_count": len(candidates),
            "largest_cells_at_sample": areas}


def find_cell_sections(tree, walk, *, axis, target_area_m2, position_range_m=None):
    """Find area matches in a closed range of asset-local plane coordinates.

    An exact area certifies every coordinate in the corresponding band. A
    target between distinct area bounds only makes that band a candidate.
    The default range is the root. Coordinates requested outside the root
    have zero area, as in a single-plane measurement.
    """
    if axis not in ("x", "y", "z"):
        raise WorldError("cell section search requires a local x/y/z axis")
    if not finite_number(target_area_m2) or target_area_m2 < 0:
        raise WorldError("target_area_m2 must be a finite nonnegative number")
    if walk.get("slice") is not None:
        raise WorldError("section search requires a walk over a volume selection")

    normal = "xyz".index(axis)
    layers = 1 << tree["max_depth"]
    root_min = tree["origin_m"][normal]
    pitch = tree["root_size_m"] / layers
    root_max = root_min + layers * pitch
    covered = walk.get("position_range")
    if position_range_m is None:
        position_range_m = covered["position_range_m"] if covered else (root_min, root_max)
    validate_position_range(position_range_m)
    start, end = position_range_m
    if covered and (axis != covered["axis"] or start < covered["position_range_m"][0]
                    or end > covered["position_range_m"][1]):
        raise WorldError("section search exceeds the walk's axial coverage")
    area_unit = (Fraction(tree["root_size_m"]) / layers) ** 2
    target_units = Fraction(target_area_m2) / area_unit
    bands = []

    def consider(lo, hi, include_lo, include_hi, lower, upper):
        if not lower <= target_units <= upper:
            return
        include_lo = include_lo or start > lo
        include_hi = include_hi or end < hi
        lo, hi = max(lo, start), min(hi, end)
        if lo > hi or (lo == hi and not (include_lo and include_hi)):
            return
        sample = lo / 2 + hi / 2
        sample = max(lo, min(hi, sample))
        if (sample <= lo and not include_lo) or (sample >= hi and not include_hi):
            sample = lo if include_lo else hi
        bands.append({"position_range_m": [lo, hi], "lower_inclusive": include_lo,
                      "upper_inclusive": include_hi, "sample_position_m": sample,
                      "area_interval_m2": _area_interval(lower, upper, area_unit),
                      "status": "certified" if lower == upper else "possible"})

    if start < root_min:
        consider(start, root_min, True, False, 0, 0)

    event_segments = 0
    if end >= root_min and start <= root_max:
        events = _area_events(tree, walk, normal)
        # Adjacent cells of different sizes can start and stop at the same
        # layer without changing the section. Keep only genuine area changes.
        edges = {i for i, change in events.items() if any(change)}
        edges.update((0, layers))
        lower = upper = 0
        for first, last in pairwise(sorted(edges)):
            lower += events[first][0]
            upper += events[first][1]
            lo, hi = root_min + first * pitch, root_min + last * pitch
            if hi < start or (hi == start and last != layers) or lo > end:
                continue
            event_segments += 1
            consider(lo, hi, True, last == layers, lower, upper)

    if end > root_max:
        consider(root_max, end, False, True, 0, 0)
    certified_count = sum(band["status"] == "certified" for band in bands)
    return {"axis": axis, "target_area_m2": target_area_m2, "search_range_m": list(position_range_m),
            "boundary_policy": "lower_inclusive_upper_exclusive_except_root_top",
            "status": "certified" if certified_count else "possible" if bands else "excluded",
            "certified_band_count": certified_count, "possible_band_count": len(bands) - certified_count,
            "bands": bands, "profile_segments": event_segments, "frontier_count": len(walk["frontier"]),
            "priority_recheck": _priority_recheck(tree, walk, normal, bands)}
