"""Render the occupancy of cells intersecting an asset-local plane as text."""

from ...core.errors import WorldError
from ..assets.voxel_assets import _decode_morton


_MAX_SIDE = 96
_SYMBOLS = {"solid": "#", "empty": ".", "boundary": "~", "unknown": "?", "mixed": "+"}


def ascii_cell_slice(tree, walk, depth):
    """Project the same disjoint regions, visited cells and frontier as the selection receipt."""
    axis = walk["slice"]["axis"]
    position = walk["slice"]["position_m"]
    normal = "xyz".index(axis)
    horizontal, vertical = [i for i in range(3) if i != normal]
    regions = walk["regions"]
    # An explicitly selected region can be finer than the requested stop depth.
    grid_depth = max(depth, max((r["depth"] for r in regions), default=0))
    pitch = tree["root_size_m"] / (1 << grid_depth)
    result = {
        "coordinate_space": "asset_local", "axis": axis, "position_m": position,
        "boundary_policy": walk["slice"]["boundary_policy"],
        "grid_depth": grid_depth, "cell_size_m": pitch,
        "column_direction": "+" + "xyz"[horizontal], "row_direction": "-" + "xyz"[vertical],
        "legend": {**{symbol: state for state, symbol in _SYMBOLS.items()},
                   ":": "coarser_boundary_cell_cover", "!": "unread", "_": "outside_selection",
                   "/": "excluded_by_state_filter"},
        "first_pixel_center_m": None, "width": 0, "height": 0, "rows": [],
    }
    if not regions:
        return result

    def rectangle(address):
        size = 1 << (grid_depth - address["depth"])
        coordinates = _decode_morton(address["morton"], address["depth"])
        u, v = coordinates[horizontal] * size, coordinates[vertical] * size
        return u, v, u + size, v + size

    selected = [rectangle(region) for region in regions]
    u0 = min(rect[0] for rect in selected)
    v0 = min(rect[1] for rect in selected)
    u1 = max(rect[2] for rect in selected)
    v1 = max(rect[3] for rect in selected)
    width, height = u1 - u0, v1 - v0
    if max(width, height) > _MAX_SIDE:
        raise WorldError(f"ASCII slice spans {width} x {height} cells. Use a smaller local_box_m, "
                         f"narrower selection or lower depth for at most {_MAX_SIDE} per side.")

    rows = [bytearray(b"_" * width) for _ in range(height)]

    def paint(rect, symbol):
        left, bottom, right, top = rect
        run = symbol.encode("ascii") * (right - left)
        for row in range(v1 - top, v1 - bottom):
            rows[row][left - u0:right - u0] = run

    for rect in selected:
        paint(rect, "/")
    for region in walk["frontier"]:
        paint(rectangle(region), "!")
    for cell in walk["cells"]:
        symbol = _SYMBOLS[cell["state"]]
        # A coarse boundary leaf only establishes that a surface occurs somewhere
        # in the parent cube. Mark the cover without inventing fine boundaries.
        if cell["state"] == "boundary" and cell["evidence_depth"] < grid_depth:
            symbol = ":"
        paint(rectangle(cell), symbol)

    center = list(tree["origin_m"])
    center[horizontal] += (u0 + 0.5) * pitch
    center[vertical] += (v1 - 0.5) * pitch
    center[normal] = position
    result.update(first_pixel_center_m=center, width=width, height=height,
                  rows=[row.decode("ascii") for row in rows])
    return result
