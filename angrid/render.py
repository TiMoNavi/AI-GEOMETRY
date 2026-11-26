"""Deterministic orthographic PNG views of the metre-based cube world."""

from array import array
from base64 import b64encode
from itertools import product
import math
import struct
import zlib

from .world import WorldError, cell_corner_m, validate_world


MIN_IMAGE_SIZE, MAX_IMAGE_SIZE, DEFAULT_IMAGE_SIZE = 64, 1024, 512

# Unit vectors pointing from the subject towards the camera.
_ISO = 1 / math.sqrt(3)
_TOWARDS_CAMERA = {
    "front": (0, -1, 0), "back": (0, 1, 0),
    "left": (-1, 0, 0), "right": (1, 0, 0),
    "top": (0, 0, 1), "bottom": (0, 0, -1),
    "isometric": (_ISO, -_ISO, _ISO),
}
VIEW_NAMES = tuple(_TOWARDS_CAMERA)

# Background, outlines, X/Y/Z faces, then X/Y/Z selected faces.
_PALETTE = bytes((244, 247, 245,  49, 68, 67,
                  133, 156, 155,  176, 197, 193,  213, 225, 218,
                  36, 129, 100,   70, 171, 129,   139, 217, 164))


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0])


def _png(width, height, pixels):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    # Indexed PNG, 8 bits per pixel, with an unfiltered scanline after each filter byte.
    rows = b"".join(b"\0" + pixels[start:start + width] for start in range(0, len(pixels), width))
    header = struct.pack(">IIBBBBB", width, height, 8, 3, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"PLTE", _PALETTE)
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def _draw_face(vertices, depth_dx, depth_dy, face_id, width, height, depths, faces):
    """Scan-convert a convex projected face at pixel centres with an affine depth plane."""
    edges = list(zip(vertices, vertices[1:] + vertices[:1]))
    x0, y0, depth0 = vertices[0]
    ys = [p[1] for p in vertices]
    for y in range(max(0, math.ceil(min(ys) - 0.5)), min(height, math.ceil(max(ys) - 0.5))):
        scan_y = y + 0.5
        hits = [ax + (scan_y - ay) * (bx - ax) / (by - ay)
                for (ax, ay, _), (bx, by, _) in edges if min(ay, by) <= scan_y < max(ay, by)]
        if len(hits) < 2:
            continue
        left = max(0, math.ceil(min(hits) - 0.5))
        right = min(width, math.ceil(max(hits) - 0.5))
        row_depth = depth0 + (scan_y - y0) * depth_dy
        for x in range(left, right):
            depth = row_depth + (x + 0.5 - x0) * depth_dx
            index = y * width + x
            if depth > depths[index]:
                depths[index] = depth
                faces[index] = face_id


def _render(cubes, origin, view, width, height, empty_cell_size):
    near = _TOWARDS_CAMERA[view]
    nominal_up = (0, 1, 0) if view in ("top", "bottom") else (0, 0, 1)
    right = _cross(nominal_up, near)
    norm = math.hypot(*right)
    right = tuple(value / norm for value in right)
    up = _cross(near, right)

    # Project cube centres and expand by each cell's support radius on each axis.
    # A cube hidden behind another along the viewing ray does not change the image scale.
    basis = (right, up, near)
    projected = [tuple(_dot(corner, axis) + size * (sum(axis) / 2) for axis in basis)
                 for corner, _, size in cubes]
    midpoint, span = [], []
    for axis_index, axis in enumerate(basis):
        half_width = sum(map(abs, axis)) * 0.5
        low = min((p[axis_index] - size * half_width for p, (_, _, size) in zip(projected, cubes)),
                  default=-empty_cell_size * half_width)
        high = max((p[axis_index] + size * half_width for p, (_, _, size) in zip(projected, cubes)),
                   default=empty_cell_size * half_width)
        midpoint.append(low * 0.5 + high * 0.5)
        span.append(high - low)
    scale = max(span[0] / (width * 0.9), span[1] / (height * 0.9))
    center = [origin[i] + sum(midpoint[j] * axis[i] for j, axis in enumerate(basis)) for i in range(3)]
    if not (0 < scale < math.inf and all(map(math.isfinite, center))):
        raise WorldError("scene extent cannot be represented at this image scale")
    camera = {"projection": "orthographic", "view_direction": [-value for value in near],
              "up": list(up), "right": list(right), "center_m": center, "meters_per_pixel": scale}

    # The eight relative offsets depend on each voxel's stored width.
    signs = list(product((-1, 1), repeat=3))
    visible = []
    for axis, towards in enumerate(near):
        if towards:
            indices = [i for i, sign in enumerate(signs) if sign[axis] * towards > 0]
            a, b, c, d = indices
            visible.append((axis, (a, b, d, c), -scale * right[axis] / towards,
                            scale * up[axis] / towards))
    faces = array("I", [0]) * (width * height)
    depths = array("d", [-math.inf]) * (width * height)
    colors = bytearray([0])
    offsets_by_size = {size: [tuple((_dot(sign, axis) / 2) * size for axis in basis) for sign in signs]
                       for size in {cube[2] for cube in cubes}}
    for (_, selected, size), (cx, cy, cz) in zip(cubes, projected):
        offsets = offsets_by_size[size]
        vertices = [(width / 2 + ((cx - midpoint[0]) + dx) / scale,
                     height / 2 - ((cy - midpoint[1]) + dy) / scale,
                     (cz - midpoint[2]) + dz) for dx, dy, dz in offsets]
        for axis, indices, depth_dx, depth_dy in visible:
            colors.append(2 + axis + (3 if selected else 0))
            _draw_face([vertices[i] for i in indices], depth_dx, depth_dy,
                       len(colors) - 1, width, height, depths, faces)

    pixels = bytearray(width * height)
    for i, face in enumerate(faces):
        if face:
            # All geometry fits inside the 5% image margins; adjacent reads stay in bounds.
            edge = (face != faces[i - 1] or face != faces[i + 1] or
                    face != faces[i - width] or face != faces[i + width])
            pixels[i] = 1 if edge else colors[face]
    return {"view": view, "mime_type": "image/png", "width": width, "height": height,
            "data": b64encode(_png(width, height, pixels)).decode("ascii"), "camera": camera}


def render_views(world, selection, views, width=DEFAULT_IMAGE_SIZE, height=DEFAULT_IMAGE_SIZE, *,
                 geometry_assets=None):
    """Return images in request order. The world point center_m maps to (width/2, height/2)
    from the image's top left, with pixel (i, j) sampled at (i + 0.5, j + 0.5).
    """
    validate_world(world)
    if any(type(n) is not int or not MIN_IMAGE_SIZE <= n <= MAX_IMAGE_SIZE for n in (width, height)):
        raise WorldError(f"width and height must be integers from {MIN_IMAGE_SIZE} to {MAX_IMAGE_SIZE}")
    if (not isinstance(views, (list, tuple)) or not 1 <= len(views) <= len(VIEW_NAMES)
            or not all(isinstance(view, str) and view in VIEW_NAMES for view in views)
            or len(set(views)) != len(views)):
        raise WorldError("views must contain one or more distinct supported view names")

    from .importers import iter_asset_voxels

    selected = set(selection)
    geometry_assets = geometry_assets or {}
    cubes = []
    for entity in sorted(world["entities"], key=lambda item: item["id"]):
        if entity.get("geometry_ref"):
            asset = geometry_assets.get(entity["geometry_ref"])
            if asset is None:
                raise WorldError(f"missing geometry asset: {entity['geometry_ref']}")
            for _, _state, corner, size in iter_asset_voxels(asset):
                translated = tuple(corner[axis] + entity["translation_m"][axis] for axis in range(3))
                cubes.append((translated, entity["id"] in selected, size))
        else:
            cubes.append((cell_corner_m(world, entity), entity["id"] in selected, world["cell_size_m"]))
    if cubes:
        minimum = tuple(min(corner[axis] for corner, _, _ in cubes) for axis in range(3))
        maximum = tuple(max(corner[axis] + size for corner, _, size in cubes) for axis in range(3))
        origin = tuple(low * 0.5 + high * 0.5 for low, high in zip(minimum, maximum))
    else:
        origin = (0, 0, 0)
    rebased = [(tuple(value - base for value, base in zip(corner, origin)), marked, size)
               for corner, marked, size in cubes]
    return [_render(rebased, origin, view, width, height, world["cell_size_m"]) for view in views]
