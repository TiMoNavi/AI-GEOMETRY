"""Intersect a material selection with an arbitrary asset-local half-space."""

from fractions import Fraction

from ...core.errors import WorldError
from ...core.validation import finite_number
from ..assets.voxel_assets import MAX_OCTREE_DEPTH, _decode_morton
from .cell_asset import CellAssetBuilder


def _vector(values, name):
    if not isinstance(values, (list, tuple)) or len(values) != 3 or not all(map(finite_number, values)):
        raise WorldError(f"{name} must contain three finite numbers")
    return tuple(map(Fraction, values))


def build_cell_clip(tree, walk, *, plane_point_m, plane_normal, keep_side="positive",
                    source_asset_ref, source_part_id, max_output_nodes=32768, extra_levels=0):
    """Clip the positive-volume material, omitting any isolated tangent remnants.

    Subdivision resolves the given plane within a solid leaf. It cannot resolve
    the location of original material in an uncertain leaf. Such cells keep
    only their possible coverage wherever the cutting plane crosses them.
    """
    point = _vector(plane_point_m, "plane_point_m")
    normal = _vector(plane_normal, "plane_normal")
    if not any(normal):
        raise WorldError("plane_normal must be nonzero")
    if keep_side not in ("positive", "negative"):
        raise WorldError("keep_side must be positive or negative")
    if type(extra_levels) is not int or not 0 <= extra_levels <= MAX_OCTREE_DEPTH - tree["max_depth"]:
        raise WorldError("extra_levels exceeds the available octree depth")
    if not walk["complete"] or walk["frontier"] or walk.get("slice") is not None:
        raise WorldError("clipping requires a complete selection walk without a slice filter")

    if keep_side == "negative":
        normal = tuple(-a for a in normal)
    depth_limit = tree["max_depth"] + extra_levels
    grid = {**tree, "max_depth": depth_limit}
    builder = CellAssetBuilder(grid, max_output_nodes)

    # Evaluate the signed support interval in integers. This includes the
    # exact binary input point, root origin, pitch and plane coefficients.
    pitch = Fraction(tree["root_size_m"]) / (1 << depth_limit)
    base = sum(n * (Fraction(o) - p) for n, o, p in zip(normal, tree["origin_m"], point))
    coefficients = tuple(n * pitch for n in normal)
    scale = max(a.denominator for a in (*coefficients, base))
    base = int(base * scale)
    direction = tuple(int(a * scale) for a in coefficients)
    low_step = sum(min(0, a) for a in direction)
    high_step = sum(max(0, a) for a in direction)
    octant_offsets = [sum(direction[i] for i in range(3) if octant & (1 << i)) for octant in range(8)]

    def clip(depth, key, width, corner_value, state):
        if corner_value + high_step * width <= 0:
            return
        if corner_value + low_step * width >= 0:
            builder.add_leaf(depth, key, state)
            return
        crossed_state = "boundary" if state == "solid" else "unknown"
        if depth == depth_limit:
            builder.add_leaf(depth, key, crossed_state)
            return
        child_width = width // 2
        # Any children of a previously uncertain leaf have only possible material.
        child_state = "solid" if state == "solid" else "unknown"
        for octant, step in enumerate(octant_offsets):
            clip(depth + 1, key * 8 + octant, child_width, corner_value + step * child_width, child_state)

    for leaf in walk["cells"]:
        state = leaf["state"]
        if state == "empty":
            continue
        if state not in ("boundary", "unknown", "solid"):
            raise WorldError("clipping requires stored occupancy leaves")
        depth, key = leaf["depth"], leaf["morton"]
        width = 1 << (depth_limit - depth)
        coord = _decode_morton(key, depth)
        corner_value = base + width * sum(c * i for c, i in zip(direction, coord))
        clip(depth, key, width, corner_value, state)

    source = {"format": "angrid_cell_clip", "asset_ref": source_asset_ref, "part_id": source_part_id,
              "regions": walk["regions"], "plane_point_m": list(plane_point_m), "plane_normal": list(plane_normal),
              "keep_side": keep_side, "extra_levels": extra_levels}
    return builder.asset("clip", source)
