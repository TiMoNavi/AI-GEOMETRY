"""Assemble disjoint material leaves into a bounded, persistent voxel asset."""

import math

from ...core.errors import WorldError
from ..assets.voxel_assets import MAX_TOTAL_VOXELS, _asset_digest, _cell_bounds, validate_voxel_asset


class CellAssetBuilder:
    def __init__(self, grid, max_nodes):
        if type(max_nodes) is not int or not 1 <= max_nodes <= MAX_TOTAL_VOXELS:
            raise WorldError(f"max_output_nodes must be between 1 and {MAX_TOTAL_VOXELS}")
        self.grid = {key: grid[key] for key in ("max_depth", "origin_m", "root_size_m")}
        self.max_nodes = max_nodes
        self.nodes = {}
        self.counts = {"solid": 0, "boundary": 0, "unknown": 0}
        self.minimum = [math.inf] * 3
        self.maximum = [-math.inf] * 3

    def _insert(self, depth, morton, **value):
        if len(self.nodes) >= self.max_nodes:
            raise WorldError("generated cell asset exceeds max_output_nodes")
        self.nodes[depth, morton] = {"depth": depth, "morton": morton, **value}

    def add_leaf(self, depth, morton, state):
        self.counts[state] += 1 << (3 * (self.grid["max_depth"] - depth))
        if sum(self.counts.values()) > MAX_TOTAL_VOXELS:
            raise WorldError("generated cell asset exceeds the possible voxel budget")
        lower, upper = _cell_bounds(self.grid, depth, morton)
        for axis in range(3):
            self.minimum[axis] = min(self.minimum[axis], lower[axis])
            self.maximum[axis] = max(self.maximum[axis], upper[axis])
        self._insert(depth, morton, state=state)
        while depth:
            bit = 1 << (morton & 7)
            depth -= 1
            morton >>= 3
            ancestor = self.nodes.get((depth, morton))
            if ancestor is not None:
                ancestor["child_mask"] |= bit
                break
            self._insert(depth, morton, child_mask=bit)

    def asset(self, part_id, source):
        if not self.nodes:
            raise WorldError("empty material result has no cell asset")
        if any(lo >= hi or not all(map(math.isfinite, (lo, hi)))
               for lo, hi in zip(self.minimum, self.maximum)):
            raise WorldError("output bounds cannot be represented in local metres")
        layers = 1 << self.grid["max_depth"]
        pitch = self.grid["root_size_m"] / layers
        bounds = {"min": self.minimum, "max": self.maximum}
        tree = {**self.grid, "origin_m": list(self.grid["origin_m"]),
                "cell_size_m": pitch, "finest_cell_size_m": pitch, "summary_resolution_m": pitch,
                "dimensions_cells": [layers] * 3, "default_leaf_state": "empty",
                "nodes": [self.nodes[key] for key in sorted(self.nodes)],
                "solid_cells": self.counts["solid"], "boundary_cells": self.counts["boundary"],
                "unknown_cells": self.counts["unknown"],
                "occupied_cells": self.counts["solid"] + self.counts["boundary"]}
        asset = {"asset_format": 2, "kind": "voxel_octree", "unit": "m", "up_axis": "Z",
                 "voxel_size_m": pitch, "finest_cell_size_m": pitch, "bounds_m": bounds,
                 "voxel_bounds_m": bounds, "source": source,
                 "parts": [{"part_id": part_id, "bounds_m": bounds, "octree": tree, "triangle_count": 0,
                            "closed_mesh": None, "occupancy_semantics": "bounded_material"}]}
        asset["asset_ref"] = _asset_digest(asset)
        return validate_voxel_asset(asset)
