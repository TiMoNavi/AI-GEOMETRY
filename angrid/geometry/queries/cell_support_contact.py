"""Bound face contact from paired support-height and projected-cell evidence."""

import math
from fractions import Fraction

from shapely.affinity import affine_transform

from ...core.errors import WorldError
from ...core.rotation import rotation_matrix
from ..io.projected_grid import grid_phases
from .cell_opening_distance import _covers, _frame


def _local_support_axis(pose, world_axis):
    row = rotation_matrix(pose[0])["xyz".index(world_axis)]
    local = [i for i, value in enumerate(row) if value]
    if len(local) != 1 or abs(row[local[0]]) != 1:
        raise WorldError("support contact requires world-axis-aligned instance orientations")
    return local[0], row[local[0]]


def support_contact(first, second, axis, first_side, second_side):
    import numpy as np
    from ..queries.queries import _float_enclosure

    if axis not in "xyz" or first_side not in ("min", "max") or second_side not in ("min", "max"):
        raise WorldError("support contact requires a world axis and a min/max support on both selections")
    first_grid_set, pose_a = first
    second_grid_set, pose_b = second
    grids = []
    for grid, pose, side in ((first_grid_set, pose_a, first_side), (second_grid_set, pose_b, second_side)):
        local_index, world_sign = _local_support_axis(pose, axis)
        local_axis = "xyz"[local_index]
        local_side = side if world_sign > 0 else "max" if side == "min" else "min"
        support_kind = "lower_support" if local_side == "min" else "upper_support"
        support = next((g for g in grid if g["axis"] == local_axis and g["kind"] == support_kind), None)
        if support is None:
            raise WorldError("each selection requires the chosen support grid")
        world_axis = "xyz".index(axis)
        direction = _frame(support, pose)[1][world_axis]
        if abs(direction) != 1:
            raise WorldError("support face contact requires an axis-aligned world support plane")
        index_interval = support["support_index"]
        low = Fraction(support["origin_m"][local_index]) + index_interval[0] * Fraction(support["pitch_m"])
        high = Fraction(support["origin_m"][local_index]) + index_interval[1] * Fraction(support["pitch_m"])
        translation = Fraction(pose[1][world_axis])
        if direction < 0:
            low, high = -high, -low
        height = (translation + low, translation + high)
        grids.append((support, pose, _covers(support), height, support))

    grid_a, pose_a, cover_a, support_a, support_grid_a = grids[0]
    grid_b, pose_b, cover_b, support_b, support_grid_b = grids[1]
    plane, up, origin = _frame(grid_a, pose_a)
    plane_b, up_b, origin_b = _frame(grid_b, pose_b)
    if not np.array_equal(up, up_b) or not np.array_equal(plane.T @ plane_b, np.eye(2)):
        raise WorldError("support footprints must use parallel projection planes")

    def transform(cover, base, pose):
        inner, outer = cover
        plane_part, direction, offset = _frame(base, pose)
        matrix = plane.T @ plane_part
        delta = plane.T @ (offset - origin)
        args = [*matrix[0], *matrix[1], *delta]
        return affine_transform(inner, args), affine_transform(outer, args)

    inner_a, outer_a = transform(cover_a, grid_a, pose_a)
    inner_b, outer_b = transform(cover_b, grid_b, pose_b)
    scale = max(1., *(abs(float(x)) for x in (*origin, *origin_b)))
    pad = 128 * math.ulp(scale)
    overlap_low = inner_a.intersection(inner_b).area
    overlap_high = outer_a.intersection(outer_b).area
    heights = [_float_enclosure(x) for x in support_a], [_float_enclosure(x) for x in support_b]
    delta = [heights[0][0][0] - heights[1][1][1] - pad,
             heights[0][1][1] - heights[1][0][0] + pad]
    equal_support = heights[0][0][0] == heights[0][1][1] == heights[1][0][0] == heights[1][1][1]
    if equal_support:
        delta = [0., 0.]
    area = [_float_enclosure(Fraction(overlap_low))[0], _float_enclosure(Fraction(overlap_high))[1]]
    return {"geometry_basis": "paired_imported_projected_square_cells",
            "measurement_target": "projected_support_face_contact",
            "coordinate_space": "world", "support_axis": axis,
            "first_support_interval_m": [_float_enclosure(support_a[0])[0], _float_enclosure(support_a[1])[1]],
            "second_support_interval_m": [_float_enclosure(support_b[0])[0], _float_enclosure(support_b[1])[1]],
            "signed_height_difference_interval_m": delta, "projected_overlap_area_interval_m2": area,
            "status": ("face_contact" if equal_support and overlap_low > 0 else
                       "separated" if delta[0] > 0 or delta[1] < 0 else
                       "not_face_contact" if overlap_high == 0 else "unresolved"),
            "strictly_equal_support_planes": equal_support,
            "indexed_support_blocks": sum(len(rows) for grid in (grid_a, grid_b) for _, rows in grid_phases(grid)),
            "support_evidence": [
                {"input": "first", "side": first_side, "axis": axis, "local_axis": support_grid_a["axis"],
                 "kind": support_grid_a["kind"], "support_index": support_grid_a["support_index"],
                 "pitch_m": grid_a["pitch_m"], "translation_m": list(pose_a[1])},
                {"input": "second", "side": second_side, "axis": axis, "local_axis": support_grid_b["axis"],
                 "kind": support_grid_b["kind"], "support_index": support_grid_b["support_index"],
                 "pitch_m": grid_b["pitch_m"], "translation_m": list(pose_b[1])}],
            "uncertainty": ("support-plane cell inner/outer enclosure" if overlap_low != overlap_high
                            else "exact support-plane grid union")}
