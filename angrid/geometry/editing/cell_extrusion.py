"""Build a voxel asset by sweeping a selected projection along a local grid axis."""

from bisect import bisect_right
from fractions import Fraction
import math
import sys

from ...core.errors import WorldError
from ...core.validation import finite_number
from ..assets.voxel_assets import MAX_OCTREE_DEPTH
from ..queries.cell_measurements import _planar_span
from .cell_asset import CellAssetBuilder


class _PlanarMask:
    """Disjoint runs of finest quadtree indices permit logarithmic square tests."""

    def __init__(self, spans):
        self.starts = []
        self.ends = []
        for lo, hi in sorted(spans):
            if self.ends and lo <= self.ends[-1]:
                self.ends[-1] = max(self.ends[-1], hi)
            else:
                self.starts.append(lo)
                self.ends.append(hi)

    def coverage(self, start, end):
        index = bisect_right(self.ends, start)
        if index == len(self.ends) or self.starts[index] >= end:
            return "empty"
        if self.starts[index] <= start and end <= self.ends[index]:
            return "full"
        return "partial"


def build_cell_extrusion(tree, walk, *, axis, start_m, end_m, source_asset_ref,
                         source_part_id, max_output_nodes=32768):
    """Return a validated v2 manifest. Output remains in the source part's coordinates.

    Unknown footprint tiles remain unknown. A known filled tile intersecting
    a fractional end layer provides a boundary, while a full axial layer is solid.
    Processing an incomplete traversal would bake the query budget into the shape.
    """
    if axis not in ("x", "y", "z") or not finite_number(start_m) or not finite_number(end_m):
        raise WorldError("extrusion requires a local x/y/z axis and finite endpoints")
    if not walk["complete"] or walk["frontier"]:
        raise WorldError("extrusion requires a complete selection walk; increase max_nodes")
    n = "xyz".index(axis)
    u, v = [i for i in range(3) if i != n]
    source_depth = tree["max_depth"]
    source_size = Fraction(tree["root_size_m"])
    pitch = source_size / (1 << source_depth)
    origin = list(tree["origin_m"])
    start, end = sorted((start_m, end_m))
    if start == end:
        raise WorldError("extrusion requires distinct endpoints")
    if start < origin[n] or Fraction(end) > Fraction(origin[n]) + source_size:
        # The profile uses only the other two coordinates. Its quadtree indices
        # remain valid at the same pitch even when the output axial origin moves.
        origin[n] = start
    lo, hi = ((Fraction(m) - Fraction(origin[n])) / pitch for m in (start, end))
    depth_limit = max(source_depth, (math.ceil(hi) - 1).bit_length())
    if depth_limit > MAX_OCTREE_DEPTH:
        raise WorldError("extrusion exceeds the maximum octree depth at the profile resolution")
    layers = 1 << depth_limit
    if pitch * layers > sys.float_info.max:
        raise WorldError("extrusion extent cannot be represented in metres")
    output_grid = {"origin_m": origin, "max_depth": depth_limit, "root_size_m": float(pitch * layers)}

    inside, possible = set(), set()
    for leaf in walk["cells"]:
        state = leaf["state"]
        if state == "empty":
            continue
        if state not in ("solid", "unknown", "boundary"):
            raise WorldError("extrusion requires a selection resolved to stored occupancy leaves")
        depth = leaf["depth"]
        span = _planar_span(depth, leaf["morton"], source_depth - depth, u, v)
        possible.add(span)
        if state == "solid":
            inside.add(span)
    if not possible:
        raise WorldError("cannot extrude an empty projected footprint")
    inner, outer = _PlanarMask(inside), _PlanarMask(possible)
    builder = CellAssetBuilder(output_grid, max_output_nodes)

    def build(depth, key, plane_key, first):
        width = layers >> depth
        if first >= hi or first + width <= lo:
            return
        span = plane_key * width ** 2
        exterior = outer.coverage(span, span + width ** 2)
        if exterior == "empty":
            return
        interior = inner.coverage(span, span + width ** 2)
        full_slab = lo <= first and first + width <= hi
        if full_slab and interior == "full":
            state = "solid"
        elif full_slab and exterior == "full" and interior == "empty":
            state = "unknown"
        elif depth == depth_limit:
            state = "boundary" if interior == "full" else "unknown"
        else:
            for octant in range(8):
                quadrant = ((octant >> u) & 1) | (((octant >> v) & 1) << 1)
                child_first = first + ((octant >> n) & 1) * (width // 2)
                build(depth + 1, key * 8 + octant, plane_key * 4 + quadrant, child_first)
            return
        builder.add_leaf(depth, key, state)

    build(0, 0, 0, 0)
    return builder.asset("extrusion", {"format": "angrid_cell_extrusion", "asset_ref": source_asset_ref,
                                      "part_id": source_part_id, "regions": walk["regions"], "axis": axis,
                                      "start_m": start_m, "end_m": end_m})
