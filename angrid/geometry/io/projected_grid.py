"""Import-time rasterization of projections and support faces into compressed square grids."""

import math
from fractions import Fraction

from ...core.errors import WorldError
from ...core.validation import finite_number


KINDS = ("projection", "lower_support", "upper_support")
MAX_BLOCKS = 100_000
HALF_CELL_OFFSETS = ((0, 0), (1, 0), (0, 1), (1, 1))


def grid_phases(grid):
    return zip(HALF_CELL_OFFSETS, (grid["blocks"], *grid.get("offset_blocks", [])))


def projection_specs(specs, part_ids):
    if specs is None:
        return []
    if not isinstance(specs, list) or not 1 <= len(specs) <= 12:
        raise WorldError("projection_grids requires 1–12 selected part grids")
    keys = set()
    for spec in specs:
        if not isinstance(spec, dict) or set(spec) != {"kind", "axis", "part_id", "pitch_m"}:
            raise WorldError("each projection grid requires part_id, axis, kind and pitch_m")
        if (spec["part_id"] not in part_ids or spec["kind"] not in KINDS or spec["axis"] not in ("x", "y", "z")
                or not finite_number(spec["pitch_m"]) or not 1e-9 <= spec["pitch_m"] <= 1e3):
            raise WorldError("invalid projection grid selection, axis, kind or pitch_m (1 nm–1 km)")
        key = (spec["part_id"], spec["axis"], spec["kind"])
        if key in keys:
            raise WorldError("duplicate projection grid for this part, kind and axis")
        keys.add(key)
    return specs


def _silhouette(mesh, axis, kind):
    import numpy as np
    from shapely import LineString, Point, Polygon, union_all

    plane_axes = [i for i in range(3) if i != axis]
    level = None
    if kind != "projection":
        level = float((min if kind == "lower_support" else max)(mesh.vertices[:, axis]))
    faces, degenerate = [], []
    for triangle in mesh.triangles:
        points = triangle if level is None else triangle[triangle[:, axis] == level]
        if not len(points):
            continue
        coords = np.unique(points[:, plane_axes], axis=0)
        if len(coords) == 3:
            polygon = Polygon(coords)
            if polygon.area > 0:
                faces.append(polygon)
                continue
        degenerate.append(LineString([coords[0], coords[-1]]) if len(coords) > 1 else Point(coords[0]))
    shape = union_all(faces)
    if shape.is_empty or not shape.is_valid or (degenerate and not shape.covers(union_all(degenerate))):
        raise WorldError("this projection/support has isolated lines or points outside its area cover")
    return shape, level


def _rasterize(shape, pitch, half_cell_offset=(0, 0)):
    from shapely import box, get_coordinates, get_parts, prepare

    # Cut at the grid lines on both sides of every vertex first. For an orthogonal
    # polygon every fine cell in each resulting block has the same classification.
    coordinates = get_coordinates(shape)
    if max(abs(float(n)) for n in coordinates.flat) / pitch > 2**48:
        raise WorldError("projection grid exceeds coordinate precision at this pitch")
    def cell_edges(value, axis):
        offset = Fraction(float(value)) / Fraction(pitch) - Fraction(half_cell_offset[axis], 2)
        return math.floor(offset), math.ceil(offset)

    cuts = [sorted({k for coord in set(coordinates[:, i]) for k in cell_edges(coord, i)}) for i in range(2)]
    dx, dy = (index / 2 for index in half_cell_offset)
    nx, ny = (len(v) - 1 for v in cuts)
    if nx * ny > MAX_BLOCKS:
        # Avoid a full Cartesian product of vertex coordinates on curved silhouettes.
        cuts = [[values[0], values[-1]] for values in cuts]
    rectilinear = all(a[0] == b[0] or a[1] == b[1] for poly in get_parts(shape)
                      for ring in (poly.exterior, *poly.interiors)
                      for a, b in zip(ring.coords, list(ring.coords)[1:]))
    shortcut = rectilinear and nx * ny <= MAX_BLOCKS
    prepare(shape)
    stack = [(x, y, u, v) for x, u in zip(cuts[0], cuts[0][1:])
             for y, v in zip(cuts[1], cuts[1][1:])]
    blocks = []
    visits = 0
    while stack:
        x, y, u, v = stack.pop()
        visits += 1
        if visits > MAX_BLOCKS:
            raise WorldError("projection grid subdivision exceeds the block budget; use a coarser pitch")
        rect = box((x+dx) * pitch, (y+dy) * pitch, (u+dx) * pitch, (v+dy) * pitch)
        if shape.covers(rect):
            blocks.append([x, y, u, v, "solid"])
        elif shape.intersects(rect) and not shape.touches(rect):
            if shortcut or (u - x == 1 and v - y == 1):
                blocks.append([x, y, u, v, "boundary"])
            elif u - x >= v - y:
                m = (x + u) // 2
                stack.extend(((x, y, m, v), (m, y, u, v)))
            else:
                m = (y + v) // 2
                stack.extend(((x, y, u, m), (x, m, u, v)))
    return blocks


def build_projection_grid(mesh, spec):
    # Round upward by only the bits needed for every integer grid edge used by
    # GEOS to be exactly representable. Respect configured minimum cell sizes.
    requested = spec["pitch_m"]
    scale = max(1., abs(mesh.vertices).max() / requested)
    if scale > 2**48:
        raise WorldError("projection grid exceeds coordinate precision at this pitch")
    bits = max(1, 49 - math.ceil(math.log2(scale)))
    quantum = 2.0 ** (math.floor(math.log2(requested)) - bits)
    pitch = math.ceil(requested / quantum) * quantum
    axis = "xyz".index(spec["axis"])
    shape, level = _silhouette(mesh, axis, spec["kind"])
    level_index = None if level is None else Fraction(level) / Fraction(pitch)
    support = None if level_index is None else [math.floor(level_index), math.ceil(level_index)]
    covers = [_rasterize(shape, pitch, offset) for offset in HALF_CELL_OFFSETS]
    if sum(map(len, covers)) > MAX_BLOCKS:
        raise WorldError("combined projection grid exceeds the block budget; use a coarser pitch")
    return {"encoding": "square_cell_blocks_v2", "axis": spec["axis"], "kind": spec["kind"],
            "pitch_m": pitch, "origin_m": [0., 0., 0.], "support_index": support,
            "blocks": covers[0], "offset_blocks": covers[1:]}


def validate_projection_grids(grids):
    if not isinstance(grids, list) or not 1 <= len(grids) <= 12:
        raise WorldError("invalid stored projection grids")
    seen = set()
    for g in grids:
        if (not isinstance(g, dict) or g.get("encoding") not in ("square_cell_blocks_v1", "square_cell_blocks_v2")
                or g.get("axis") not in ("x", "y", "z") or g.get("kind") not in KINDS
                or not finite_number(g.get("pitch_m")) or not 0 < g["pitch_m"] <= 1e3
                or not isinstance(g.get("origin_m"), list) or len(g["origin_m"]) != 3
                or not all(map(finite_number, g["origin_m"]))):
            raise WorldError("invalid stored projection grid frame")
        key = (g["axis"], g["kind"])
        if key in seen:
            raise WorldError("duplicate projected cover")
        seen.add(key)
        support = g.get("support_index")
        if g["kind"] == "projection":
            if support is not None:
                raise WorldError("unexpected support height for projection")
        elif (not isinstance(support, list) or len(support) != 2 or any(type(i) is not int for i in support)
              or not 0 <= support[1] - support[0] <= 1):
            raise WorldError("invalid quantized support height")
        offsets = g.get("offset_blocks", [])
        if not isinstance(offsets, list) or len(offsets) != (3 if g["encoding"] == "square_cell_blocks_v2" else 0):
            raise WorldError("invalid projection grid phases")
        covers = [g.get("blocks"), *offsets]
        if any(not isinstance(rows, list) or not rows for rows in covers) or sum(map(len, covers)) > MAX_BLOCKS:
            raise WorldError("invalid projection grid block count")
        for b in (block for rows in covers for block in rows):
            if (not isinstance(b, list) or len(b) != 5 or b[4] not in ("solid", "boundary")
                    or any(type(i) is not int or abs(i) > 2**48 for i in b[:4]) or b[0] >= b[2] or b[1] >= b[3]):
                raise WorldError("invalid projection grid block")
