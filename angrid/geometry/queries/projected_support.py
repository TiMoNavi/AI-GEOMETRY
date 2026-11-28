"""World-axis support bounds from immutable projected square cells."""

from fractions import Fraction

from ...core.errors import WorldError
from ...core.rotation import rotation_matrix
from ..io.projected_grid import grid_phases
from .queries import _float_enclosure


def projected_axis_interval(grids, pose, axis, side):
    world = "xyz".index(axis)
    row = rotation_matrix(pose[0])[world]
    directions = [i for i, v in enumerate(row) if v != 0]
    if len(directions) != 1 or abs(row[directions[0]]) != 1:
        raise WorldError("projected support currently requires the requested world axis to align with a grid axis")
    local = directions[0]
    sign = int(row[local])
    bounds = {"min": [], "max": []}
    witnesses = []
    for grid in grids:
        normal = "xyz".index(grid["axis"])
        kind = grid["kind"]
        pitch = Fraction(grid["pitch_m"])
        origin = Fraction(grid["origin_m"][local])
        receipt = {"kind": kind, "axis": grid["axis"], "pitch_m": grid["pitch_m"]}
        if normal == local and kind != "projection":
            key = "min" if kind == "lower_support" else "max"
            indices = grid["support_index"]
            bounds[key].append(tuple(origin + pitch*i for i in indices))
            witnesses.append({**receipt, "support_index": indices})
        elif kind == "projection" and normal != local:
            coordinate = [i for i in range(3) if i != normal].index(local)
            for offset, blocks in grid_phases(grid):
                solid = [b for b in blocks if b[4] == "solid"]
                if not solid:
                    continue
                base = origin + offset[coordinate] * pitch/2
                lower = [min(b[coordinate] for b in items) for items in (blocks, solid)]
                upper = [max(b[coordinate+2] for b in items) for items in (solid, blocks)]
                bounds["min"].append(tuple(base + i*pitch for i in lower))
                bounds["max"].append(tuple(base + i*pitch for i in upper))
                witnesses.append({**receipt, "half_cell_offset": list(offset), "min_index_interval": lower,
                                  "max_index_interval": upper})
    extrema = {key: (max(a for a, _ in edges), min(b for _, b in edges)) for key, edges in bounds.items() if edges}
    if sign < 0:
        extrema = {"max" if key == "min" else "min": (-hi, -lo) for key, (lo, hi) in extrema.items()}
    needed = ("min", "max") if side == "center" else (side,)
    if any(key not in extrema for key in needed):
        return None, witnesses
    if any(low > high for low, high in extrema.values()):
        raise WorldError("stored projected support intervals disagree")
    shift = Fraction(pose[1][world])
    lo, hi = [shift + sum(extrema[key][i] for key in needed)/len(needed) for i in (0, 1)]
    return [_float_enclosure(lo)[0], _float_enclosure(hi)[1]], witnesses
