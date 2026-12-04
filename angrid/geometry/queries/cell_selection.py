"""Disjoint part-local octree selections and budgeted traversal of their occupancy."""

from fractions import Fraction
from itertools import product
from math import ceil, floor, prod

from ...core.errors import WorldError
from ...core.validation import finite_number
from ..assets.voxel_assets import MAX_OCTREE_DEPTH, _decode_morton, _morton_path
from .cell_slice import _slice_layer


WHOLE_CELL_SCAN_SCOPES = {
    "geometry-select-cells": ("whole_cell_inventory",),
    "geometry-group-cells": ("whole_connectivity",),
    "geometry-measure-cells": ("whole_volume", "whole_projection", "whole_support"),
    "geometry-track-cell-layers": ("whole_layer_sections",),
}


def _address(depth, morton):
    return {"depth": depth, "morton": morton}


def box_index_window(tree, box, depth):
    """Half-open integer spans of cells whose interiors intersect a local box."""
    if (not isinstance(box, (list, tuple)) or len(box) != 2
            or any(not isinstance(point, (list, tuple)) or len(point) != 3
                   or not all(map(finite_number, point)) for point in box)
            or any(lower >= upper for lower, upper in zip(*box))):
        raise WorldError("local_box_m requires two ordered finite 3D corners with positive volume")
    width = Fraction(tree["root_size_m"]) / (1 << depth)
    return [(floor((Fraction(lo) - Fraction(o)) / width), ceil((Fraction(hi) - Fraction(o)) / width))
            for lo, hi, o in zip(*box, tree["origin_m"])]


def broad_part_window(tree, bounds, box, depth):
    """Return overlapping grid spans only when each covers at least 90% of the part envelope."""
    if any(lo >= hi for lo, hi in zip(bounds["min"], bounds["max"])):
        return None
    part = [(max(0, lo), min(1 << depth, hi)) for lo, hi in
            box_index_window(tree, [bounds["min"], bounds["max"]], depth)]
    query = part if box is None else box_index_window(tree, box, depth)
    overlaps = [(max(lo, a), min(hi, b)) for (lo, hi), (a, b) in zip(part, query)]
    for (start, end), (lo, hi) in zip(overlaps, part):
        if end <= start or 10 * (end - start) < 9 * (hi - lo):
            return None
    return overlaps


def regions_fill_window(regions, max_depth, depth, spans):
    """Check the union of selected Morton cells against the window without reading the tree."""
    if regions is None:
        return True
    shift = max_depth - depth
    window = [(lo << shift, hi << shift) for lo, hi in spans]
    volume = prod(hi - lo for lo, hi in window)
    covered = 0
    for address in normalize_regions(regions, max_depth):
        d = address["depth"]
        width = 1 << (max_depth - d)
        location = _decode_morton(address["morton"], d)
        covered += prod(max(0, min((i + 1) * width, hi) - max(i * width, lo))
                        for i, (lo, hi) in zip(location, window))
        if 10 * covered >= 9 * volume:
            return True
    return False


def normalize_regions(regions, max_depth):
    """Canonicalize a union of Morton cubes. None selects the root, [] the empty set."""
    if type(max_depth) is not int or not 0 <= max_depth <= MAX_OCTREE_DEPTH:
        raise WorldError("invalid octree maximum depth")
    if regions is None:
        return [_address(0, 0)]
    if not isinstance(regions, list):
        raise WorldError("regions must be an array of octree addresses")

    by_depth = [set() for _ in range(max_depth + 1)]
    for region in regions:
        if not isinstance(region, dict) or region.keys() != {"depth", "morton"}:
            raise WorldError("each region must have depth and morton")
        depth, morton = region["depth"], region["morton"]
        if type(depth) is not int or not 0 <= depth <= max_depth:
            raise WorldError("region depth exceeds the octree address range")
        if type(morton) is not int or not 0 <= morton < 1 << (3 * depth):
            raise WorldError("region morton must name a cell at the requested depth")
        by_depth[depth].add(morton)

    # A complete sibling group is exactly its parent, at any resolution.
    for depth in range(max_depth, 0, -1):
        by_parent = {}
        for morton in by_depth[depth]:
            parent = morton >> 3
            by_parent[parent] = by_parent.get(parent, 0) | (1 << (morton & 7))
        for parent, mask in by_parent.items():
            if mask == 255:
                by_depth[depth - 1].add(parent)
                by_depth[depth].difference_update(range(parent * 8, parent * 8 + 8))
    result = []
    for depth, keys in enumerate(by_depth):
        for morton in sorted(keys):
            if not any(morton >> (3 * (depth - d)) in by_depth[d] for d in range(depth)):
                result.append(_address(depth, morton))
    return result


def _dyadic_spans(indices):
    """Partition a grid interval into maximal aligned power-of-two spans."""
    start, stop = indices.start, indices.stop
    while start < stop:
        size = 1 << ((stop - start).bit_length() - 1)
        if start:
            size = min(size, start & -start)
        yield start, size
        start += size


def _canonical_box_cover(ranges, depth):
    levels = [[] for _ in range(depth + 1)]
    for block in product(*map(_dyadic_spans, ranges)):
        # The shortest maximal span limits the cube. Its parent would cross
        # the box on that axis, so no eight emitted cubes can merge further.
        size = min(width for _, width in block)
        level = depth - (size.bit_length() - 1)
        axes = [range(lo // size, (lo + width) // size) for lo, width in block]
        levels[level].extend(_morton_path(point, level) for point in product(*axes))
    return [_address(level, code) for level, codes in enumerate(levels) for code in sorted(codes)]


def regions_covering_local_box(tree, local_box_m, depth, *, max_regions=65536, canonical=False):
    """Cover a local box at the requested resolution, optionally merging complete siblings."""
    if type(depth) is not int or not 0 <= depth <= tree["max_depth"]:
        raise WorldError("region depth must be within the octree address range")
    if type(max_regions) is not int or max_regions < 0:
        raise WorldError("max_regions must be a non-negative integer")
    divisions = 1 << depth
    ranges = [range(max(0, lo), min(divisions, hi)) for lo, hi in box_index_window(tree, local_box_m, depth)]
    if not all(ranges):
        return []

    count = prod(len(indices) for indices in ranges)
    if count > max_regions:
        # A candidate overview fits at most 8**3 cells before a local descent.
        for shift in range(max(1, depth - 3), depth + 1):
            candidate_count = prod(((r.stop - 1) >> shift) - (r.start >> shift) + 1 for r in ranges)
            if candidate_count <= max_regions:
                raise WorldError(f"local_box_m covers {count} cells at depth {depth} (limit {max_regions}). "
                                 f"Narrow local_box_m, or first locate candidates at depth {depth - shift} "
                                 f"({candidate_count} cells) and refine only their regions.")
        raise WorldError(f"local_box_m covers {count} cells, exceeding the {max_regions}-cell limit")

    if canonical:
        return _canonical_box_cover(ranges, depth)

    regions = []
    for x in ranges[0]:
        for y in ranges[1]:
            for z in ranges[2]:
                morton = 0
                for level in range(depth):
                    shift = depth - level - 1
                    octant = ((x >> shift) & 1) | (((y >> shift) & 1) << 1) | (((z >> shift) & 1) << 2)
                    morton = morton * 8 + octant
                regions.append(_address(depth, morton))
    return regions


def _selected_children(depth, morton, targets):
    """Partition selected descendants by octant. None means the entire cube."""
    if targets is None:
        return [(i, None) for i in range(8)]
    groups = {}
    for target_depth, target_morton in targets:
        octant = (target_morton >> (3 * (target_depth - depth - 1))) & 7
        groups.setdefault(octant, []).append((target_depth, target_morton))
    children = []
    for octant, addresses in sorted(groups.items()):
        whole = addresses[0] == (depth + 1, morton * 8 + octant)
        children.append((octant, None if whole else addresses))
    return children


def validate_position_range(positions):
    if (not isinstance(positions, (list, tuple)) or len(positions) != 2
            or not all(map(finite_number, positions)) or positions[0] > positions[1]):
        raise WorldError("position_range_m must contain two ordered finite local coordinates")
    return positions


def sampled_layers(tree, axis, positions):
    if (not isinstance(positions, (list, tuple)) or not 2 <= len(positions) <= 32
            or not all(map(finite_number, positions))
            or any(a >= b for a, b in zip(positions, positions[1:]))):
        raise WorldError("positions_m requires 2 to 32 strictly increasing finite local coordinates")
    layers = 1 << tree["max_depth"]
    pitch = tree["root_size_m"] / layers
    return [_slice_layer(tree["origin_m"][axis], pitch, layers, p) for p in positions]


def walk_selection(tree, read_node, regions=None, max_nodes=4096, *, stop_depth=None,
                   slice_axis="z", slice_m=None, position_range_m=None, positions_m=None,
                   accepted_states=None, events=None, local_box_m=None):
    """Read only occupancy along selected branches, never consulting source faces.

    Resolved cells and the unvisited frontier partition the selected space,
    restricted to cells intersecting the optional planes or closed axial range.
    Resume a frontier using the same axial constraint.
    Clipping a coarse leaf retains its evidence address. A boundary
    somewhere in a larger cube cannot establish a boundary in a smaller one.
    The visit budget counts ancestor lookups, implicit leaves and clipped outputs.
    A stop_depth limits subdivision *within* each selected region.
    When supplied, events receives one decision per visited node, plus axial
    prunes before lookup and deferred addresses at budget exhaustion, in order.
    """
    def record(action, depth, morton, reason, state=None):
        if events is not None:
            event = {"action": action, "depth": depth, "morton": morton, "reason": reason}
            if state is not None:
                event["state"] = state
            events.append(event)

    max_depth = tree["max_depth"]
    normalized = normalize_regions(regions, max_depth)
    if type(max_nodes) is not int or max_nodes < 0:
        raise WorldError("max_nodes must be a non-negative integer")
    if stop_depth is None:
        stop_depth = max_depth
    if type(stop_depth) is not int or not 0 <= stop_depth <= max_depth:
        raise WorldError("stop_depth must be within the tree's address range")
    if slice_axis not in ("x", "y", "z") or (slice_m is not None and not finite_number(slice_m)):
        raise WorldError("a slice requires an x/y/z axis and a finite local position in metres")
    axis = "xyz".index(slice_axis)
    window = None if local_box_m is None else box_index_window(tree, local_box_m, max_depth)
    if sum(v is not None for v in (slice_m, position_range_m, positions_m)) > 1:
        raise WorldError("specify one axial constraint: a single plane, sampled planes, or a closed range")
    axial_range = position_range_m
    if position_range_m is not None:
        validate_position_range(position_range_m)
    elif slice_m is not None:
        axial_range = (slice_m, slice_m)
    allowed_layers = None
    sample_planes = None
    if positions_m is not None:
        indices = sampled_layers(tree, axis, positions_m)
        active = sorted({i for i in indices if i is not None})
        sample_planes = {"axis": slice_axis, "positions_m": list(positions_m), "finest_layers": active}
        if window is not None:
            active = [i for i in active if window[axis][0] <= i < window[axis][1]]
        allowed_layers = [{i >> shift for i in active} for shift in range(max_depth, -1, -1)]
    elif axial_range is not None:
        layers = 1 << max_depth
        pitch = tree["root_size_m"] / layers
        origin = tree["origin_m"][axis]
        start = max(origin, axial_range[0])
        end = min(origin + layers * pitch, axial_range[1])
        if start > end:
            for region in normalized:
                record("prune", region["depth"], region["morton"], "axial_filter")
            normalized = []
        else:
            first = _slice_layer(origin, pitch, layers, start)
            last = _slice_layer(origin, pitch, layers, end)
            allowed_layers = [range(first >> shift, (last >> shift) + 1)
                              for shift in range(max_depth, -1, -1)]
    def window_relation(depth, morton):
        """Return outside, inside or partial overlap in finest-cell integer coordinates."""
        width = 1 << (max_depth - depth)
        spans = [(i * width, (i + 1) * width) for i in _decode_morton(morton, depth)]
        if any(end <= lo or start >= hi for (start, end), (lo, hi) in zip(spans, window)):
            return "outside"
        if all(lo <= start and end <= hi for (start, end), (lo, hi) in zip(spans, window)):
            return "inside"
        return "partial"

    if allowed_layers is not None or window is not None:
        retained = []
        for region in normalized:
            depth, morton = region["depth"], region["morton"]
            if allowed_layers is not None and _decode_morton(morton, depth)[axis] not in allowed_layers[depth]:
                record("prune", depth, morton, "axial_filter")
            elif window is not None and window_relation(depth, morton) == "outside":
                record("prune", depth, morton, "local_box")
            else:
                retained.append(region)
        normalized = retained

    # Each stack entry holds its selected subregions and any inherited state.
    # DFS keeps the full-tree frontier proportional to depth.
    stack = []
    if normalized:
        targets = [(r["depth"], r["morton"]) for r in normalized]
        stack.append((0, 0, None if targets == [(0, 0)] else targets, True, None, 0))
    cells = []
    state_filter_counts = {}
    visits = reads = 0
    while stack and visits < max_nodes:
        depth, morton, targets, stored, inherited, axial_coord = stack.pop()
        partial_box = False
        if window is not None:
            relation = window_relation(depth, morton)
            if relation == "outside":
                continue
            partial_box = relation == "partial"
        visits += 1
        if inherited is not None:
            state, evidence_depth, evidence_morton = inherited
        else:
            evidence_depth, evidence_morton = depth, morton
            if stored:
                node = read_node(depth, morton)
                reads += 1
                if node is None:
                    raise WorldError("octree index is missing an explicitly stored node")
                if "child_mask" in node:
                    if targets is not None or depth < stop_depth or partial_box:
                        record("expand", depth, morton, "stored_children", "mixed")
                        for octant, subset in reversed(_selected_children(depth, morton, targets)):
                            child_coord = 0
                            if allowed_layers is not None:
                                child_coord = 2 * axial_coord + ((octant >> axis) & 1)
                                if child_coord not in allowed_layers[depth + 1]:
                                    record("prune", depth + 1, morton * 8 + octant, "axial_filter")
                                    continue
                            present = bool(node["child_mask"] & (1 << octant))
                            stack.append((depth + 1, morton * 8 + octant, subset, present, None, child_coord))
                        continue
                    state = "mixed"
                else:
                    state = node["state"]
            else:
                state = tree["default_leaf_state"]
            if targets is not None:
                record("expand", depth, morton, "clip_to_requested_regions", state)
                clipped_state = "unknown" if state == "boundary" else state
                evidence = (clipped_state, depth, morton)
                for region_depth, region_morton in reversed(targets):
                    coord = _decode_morton(region_morton, region_depth)[axis]
                    if allowed_layers is None or coord in allowed_layers[region_depth]:
                        stack.append((region_depth, region_morton, None, False, evidence, coord))
                continue
        if partial_box:
            clipped = "unknown" if state == "boundary" else state
            if accepted_states is None or clipped in accepted_states:
                for octant in reversed(range(8)):
                    coordinate = 2 * axial_coord + ((octant >> axis) & 1)
                    if allowed_layers is None or coordinate in allowed_layers[depth + 1]:
                        stack.append((depth + 1, morton * 8 + octant, None, False,
                                      (clipped, evidence_depth, evidence_morton), coordinate))
            else:
                record("prune", depth, morton, "state_filter", clipped)
                state_filter_counts[clipped] = state_filter_counts.get(clipped, 0) + 1
            continue
        if accepted_states is None or state in accepted_states:
            record("select", depth, morton, "accepted_state", state)
            cells.append({"depth": depth, "morton": morton, "state": state,
                          "evidence_depth": evidence_depth, "evidence_morton": evidence_morton})
        else:
            record("prune", depth, morton, "state_filter", state)
            state_filter_counts[state] = state_filter_counts.get(state, 0) + 1

    frontier = []
    for depth, morton, targets, _, _, _ in reversed(stack):
        for d, m in ([(depth, morton)] if targets is None else targets):
            if window is not None and window_relation(d, m) == "outside":
                continue
            record("defer", d, m, "node_budget_reached")
            frontier.append(_address(d, m))
    slice_spec = sample_planes if slice_m is None else {
        "axis": slice_axis, "position_m": slice_m,
        "boundary_policy": "lower_inclusive_upper_exclusive_except_root_top"}
    result = {"regions": normalized, "cells": cells, "frontier": frontier, "slice": slice_spec,
              "visited_nodes": visits, "node_reads": reads, "complete": not frontier,
              "stop_reason": "node_budget_reached" if frontier else "selection_covered",
              "state_filter_counts": state_filter_counts}
    if position_range_m is not None:
        result["position_range"] = {"axis": slice_axis, "position_range_m": list(position_range_m)}
    if sample_planes is not None:
        result["sample_planes"] = sample_planes
    if window is not None:
        result["local_box_m"] = local_box_m
        result["finest_index_window"] = window
    return result
