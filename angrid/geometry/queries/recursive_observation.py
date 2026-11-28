"""Breadth-first, budgeted observation of stored part-local octree cells."""

from collections import deque
import math

from ..assets.adaptive import octree_parts
from ..assets.voxel_assets import MAX_OCTREE_DEPTH, _cell_bounds
from ...core.errors import WorldError
from ...core.validation import finite_number


MAX_OBSERVATION_NODES = 4096
CELL_STATES = ("mixed", "solid", "boundary", "empty", "unknown")


def _start_cell(read, depth, morton):
    """Descend only as far as the tree has evidence, including implicit default leaves."""
    key = 0
    for level in range(depth + 1):
        record = read(level, key)
        if record is None:
            raise WorldError("octree index is missing an explicitly stored node")
        if level == depth or "child_mask" not in record:
            return level, key, record
        octant = (morton >> (3 * (depth - level - 1))) & 7
        key = key * 8 + octant
        if not record["child_mask"] & (1 << octant):
            return level + 1, key, None


def observe_cells(asset, part_id, *, depth=0, morton=0, levels=1, max_nodes=512, axis="z", slice_m=None):
    """Observe the start cell and up to `levels` generations of its stored subdivision.

    A branch contributes all eight spatial octants, including omitted children in the
    tree's default state. A compressed leaf remains one cell at its evidence resolution.
    `max_nodes` counts emitted cells. Resolving the starting address also reads its
    ancestor path. Geometry is in asset-local metres, independent of view or instance.
    """
    if not isinstance(part_id, str) or not part_id.strip():
        raise WorldError("part_id must be a non-empty string")
    if type(depth) is not int or not 0 <= depth <= MAX_OCTREE_DEPTH:
        raise WorldError(f"depth must be between 0 and {MAX_OCTREE_DEPTH}")
    if type(morton) is not int or not 0 <= morton < (1 << (3 * depth)):
        raise WorldError("morton must name a cell at the requested depth")
    if type(levels) is not int or not 0 <= levels <= MAX_OCTREE_DEPTH:
        raise WorldError(f"levels must be between 0 and {MAX_OCTREE_DEPTH}")
    if type(max_nodes) is not int or not 1 <= max_nodes <= MAX_OBSERVATION_NODES:
        raise WorldError(f"max_nodes must be between 1 and {MAX_OBSERVATION_NODES}")
    if axis not in ("x", "y", "z") or (slice_m is not None and not finite_number(slice_m)):
        raise WorldError("a slice requires an x/y/z axis and a finite local position in metres")
    item = next(octree_parts(asset, part_id), None)
    if item is None:
        raise WorldError(f"unknown geometry part_id: {part_id}")
    _, tree, read_node = item
    if depth > tree["max_depth"]:
        raise WorldError(f"depth exceeds the stored octree maximum {tree['max_depth']}")
    default = tree["default_leaf_state"]
    axis_index = "xyz".index(axis)
    root_max = _cell_bounds(tree, 0, 0)[1][axis_index]

    def intersects(bounds):
        if slice_m is None:
            return True
        low, high = bounds[0][axis_index], bounds[1][axis_index]
        return low <= slice_m < high or low <= slice_m == high == root_max

    reads = 0

    def read(level, key):
        nonlocal reads
        reads += 1
        return read_node(level, key)

    start_depth, start_key, start = _start_cell(read, depth, morton)
    target = min(tree["max_depth"], depth + levels)
    # A known leaf covering a finer request can only be returned at its actual scale.
    # Intersect the requested subregion first so a slice outside it cannot leak in.
    queue = deque()
    if intersects(_cell_bounds(tree, depth, morton)):
        queue.append((start_depth, start_key, start is not None))
    cells = []
    summaries = {}
    while queue and len(cells) < max_nodes:
        level, key, stored = queue.popleft()
        record = None
        if stored:
            record = start if (level, key) == (start_depth, start_key) else read(level, key)
            if record is None:
                raise WorldError("octree index is missing an explicitly stored child")
        state = default if not stored else record.get("state", "mixed")
        bounds = _cell_bounds(tree, level, key)
        size = math.ldexp(tree["root_size_m"], -level)
        cell = {"depth": level, "morton": key, "state": state, "stored": stored,
                "origin_m": list(bounds[0]), "size_m": size,
                "bounds_m": {"min": list(bounds[0]), "max": list(bounds[1])}}
        cells.append(cell)
        if level not in summaries:
            summaries[level] = {"depth": level, "size_m": size, "counts": dict.fromkeys(CELL_STATES, 0)}
        summaries[level]["counts"][state] += 1
        if state != "mixed":
            continue
        mask = cell["child_mask"] = record["child_mask"]
        if level < target:
            for octant in range(8):
                child = key * 8 + octant
                if slice_m is None or intersects(_cell_bounds(tree, level + 1, child)):
                    queue.append((level + 1, child, bool(mask & (1 << octant))))

    return {
        "asset_ref": asset["asset_ref"], "part_id": part_id,
        "geometry_basis": "stored_octree_cells", "coordinate_space": "asset_local", "unit": "m",
        "state_source": "octree_child_mask_and_leaf_occupancy", "default_leaf_state": default,
        "requested": {"depth": depth, "morton": morton, "levels": levels},
        "resolved_root": {"depth": start_depth, "morton": start_key}, "target_depth": target,
        "tree_max_depth": tree["max_depth"], "max_nodes": max_nodes,
        "slice": ({"axis": axis, "position_m": slice_m,
                   "boundary_policy": "lower_inclusive_upper_exclusive_except_root_top"}
                  if slice_m is not None else None),
        "cells": cells, "returned_nodes": len(cells), "node_reads": reads,
        "level_summary": list(summaries.values()),
        "complete": not queue, "stop_reason": "node_budget_reached" if queue else "requested_region_observed",
        "frontier": [{"depth": level, "morton": key, "levels": target-level} for level, key, _ in queue],
    }
