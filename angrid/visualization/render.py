"""Deterministic orthographic PNG views of the metre-based cube world."""

from array import array
from base64 import b64encode
from itertools import product
import math
import struct
import zlib

from ..core.rotation import IDENTITY, is_lattice_rotation, rotate_cube_corner, rotate_vector, rotation_matrix
from ..core.errors import WorldError
from ..core.world import cube_local_bounds_m, geometry_world, subtree_entity_ids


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
SHEET_VIEWS = ("front", "left", "isometric", "back", "right", "top")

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


def _project(cubes, origin, view, width, height, empty_cell_size):
    near = _TOWARDS_CAMERA[view]
    nominal_up = (0, 1, 0) if view in ("top", "bottom") else (0, 0, 1)
    right = _cross(nominal_up, near)
    norm = math.hypot(*right)
    right = tuple(value / norm for value in right)
    up = _cross(near, right)

    # Project cube centres and expand by each cell's support radius on each axis.
    # A cube hidden behind another along the viewing ray does not change the image scale.
    basis = (right, up, near)
    local_bases = {axes: tuple(rotate_vector(tuple(zip(*axes)), axis) for axis in basis)
                   for axes in {cube[3] for cube in cubes}}
    projected = [tuple(_dot(center, axis) for axis in basis) for center, _, _, _ in cubes]
    radii = {axes: tuple(sum(map(abs, axis)) / 2 for axis in local_basis)
             for axes, local_basis in local_bases.items()}
    midpoint, span = [], []
    for axis_index, axis in enumerate(basis):
        half_width = sum(map(abs, axis)) * 0.5
        low = min((p[axis_index] - size * radii[axes][axis_index]
                   for p, (_, _, size, axes) in zip(projected, cubes)),
                  default=-empty_cell_size * half_width)
        high = max((p[axis_index] + size * radii[axes][axis_index]
                    for p, (_, _, size, axes) in zip(projected, cubes)),
                   default=empty_cell_size * half_width)
        midpoint.append(low * 0.5 + high * 0.5)
        span.append(high - low)
    scale = max(span[0] / (width * 0.9), span[1] / (height * 0.9))
    center = [origin[i] + sum(midpoint[j] * axis[i] for j, axis in enumerate(basis)) for i in range(3)]
    if not (0 < scale < math.inf and all(map(math.isfinite, center))):
        raise WorldError("scene extent cannot be represented at this image scale")
    camera = {"projection": "orthographic", "view_direction": [-value for value in near],
              "up": list(up), "right": list(right), "center_m": center, "meters_per_pixel": scale}
    return camera, midpoint, basis, local_bases


def _render(cubes, projection, width, height):
    camera, midpoint, basis, local_bases = projection
    scale = camera["meters_per_pixel"]
    # The eight relative offsets depend on each voxel's stored width.
    signs = list(product((-1, 1), repeat=3))
    visible = {}
    for axes, (local_right, local_up, local_near) in local_bases.items():
        faces_toward_camera = []
        for axis, towards in enumerate(local_near):
            if abs(towards) > 1e-15:
                a, b, c, d = [i for i, sign in enumerate(signs) if sign[axis] * towards > 0]
                faces_toward_camera.append((axis, (a, b, d, c), -scale * local_right[axis] / towards,
                                            scale * local_up[axis] / towards))
        visible[axes] = faces_toward_camera
    faces = array("I", [0]) * (width * height)
    depths = array("d", [-math.inf]) * (width * height)
    colors = bytearray([0])
    offsets_by_pose = {(size, axes): [tuple((_dot(sign, axis) / 2) * size for axis in local_bases[axes])
                                      for sign in signs] for size, axes in {cube[2:] for cube in cubes}}
    for center, selected, size, axes in cubes:
        cx, cy, cz = (_dot(center, axis) for axis in basis)
        offsets = offsets_by_pose[size, axes]
        vertices = [(width / 2 + ((cx - midpoint[0]) + dx) / scale,
                     height / 2 - ((cy - midpoint[1]) + dy) / scale,
                     (cz - midpoint[2]) + dz) for dx, dy, dz in offsets]
        for axis, indices, depth_dx, depth_dy in visible[axes]:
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
    return pixels


def _image(view, width, height, pixels, **metadata):
    return {"view": view, "mime_type": "image/png", "width": width, "height": height,
            "data": b64encode(_png(width, height, pixels)).decode("ascii"), **metadata}


def _render_sheet(cubes, projections, width, height):
    from PIL import Image, ImageDraw, ImageFont

    columns = min(3, len(projections))
    caption_height = 19
    sheet_width = columns * width
    sheet_height = math.ceil(len(projections) / columns) * (height + caption_height)
    canvas = Image.new("P", (sheet_width, sheet_height))
    canvas.putpalette(_PALETTE)
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.load_default(size=15 if width >= 220 else 11)
    panels = []
    scale = max(frame[0]["meters_per_pixel"] for _, frame in projections)
    camera_sides = {"front": "-Y", "back": "+Y", "left": "-X", "right": "+X", "top": "+Z",
                    "bottom": "-Z", "isometric": "+X -Y +Z"}
    for index, (view, frame) in enumerate(projections):
        x = (index % columns) * width
        y = (index // columns) * (height + caption_height)
        camera = frame[0]
        camera["meters_per_pixel"] = scale
        pixels = _render(cubes, frame, width, height)
        canvas.paste(Image.frombytes("P", (width, height), bytes(pixels)), (x, y))
        label = f"{view.title()} ({camera_sides[view]})"
        if draw.textlength(label, font=font) > width - 8:
            label = view.title()
        draw.text((x + 4, y + height + 2), label, fill=1, font=font)
        if width >= 220:
            scale_text = f"{scale:.3g} m/px"
            draw.text((x + width - 5 - draw.textlength(scale_text, font=font), y + height + 2),
                      scale_text, fill=1, font=font)
        panels.append({"view": view, "x": x, "y": y, "width": width, "height": height, "camera": camera})
    return _image("sheet", sheet_width, sheet_height, canvas.tobytes(), panels=panels, meters_per_pixel=scale)


def render_views(world, selection, views, width=DEFAULT_IMAGE_SIZE, height=DEFAULT_IMAGE_SIZE, *,
                 geometry_assets=None, entity_ids=None, part_id=None, layout="separate"):
    """Return images in request order. The world point center_m maps to (width/2, height/2)
    from the image's top left, with pixel (i, j) sampled at (i + 0.5, j + 0.5).
    """
    raw_world = world
    world = geometry_world(raw_world)
    if any(type(n) is not int or not MIN_IMAGE_SIZE <= n <= MAX_IMAGE_SIZE for n in (width, height)):
        raise WorldError(f"width and height must be integers from {MIN_IMAGE_SIZE} to {MAX_IMAGE_SIZE}")
    if (not isinstance(views, (list, tuple)) or not 1 <= len(views) <= len(VIEW_NAMES)
            or not all(isinstance(view, str) and view in VIEW_NAMES for view in views)
            or len(set(views)) != len(views)):
        raise WorldError("views must contain one or more distinct supported view names")
    if layout not in ("separate", "sheet"):
        raise WorldError("layout must be separate or sheet")

    from ..geometry.assets.voxel_assets import iter_asset_voxels

    selected = subtree_entity_ids(raw_world, selection) if raw_world["format_version"] >= 3 else set(selection)
    geometry_assets = geometry_assets or {}
    cubes = []
    entities = sorted((entity for entity in world["entities"] if entity_ids is None or entity["id"] in entity_ids),
                      key=lambda item: item["id"])
    origin = entities[0]["translation_m"] if entities else (0, 0, 0)
    for entity in entities:
        axes = entity.get("rotation_axes", IDENTITY)
        lattice = is_lattice_rotation(axes)
        matrix = tuple(map(tuple, rotation_matrix(IDENTITY if lattice else axes)))
        shift = tuple(x - base for x, base in zip(entity["translation_m"], origin))
        if entity.get("geometry_ref"):
            asset = geometry_assets.get(entity["geometry_ref"])
            if asset is None:
                raise WorldError(f"missing geometry asset: {entity['geometry_ref']}")
            cells = ((corner, size) for _, _, corner, size in iter_asset_voxels(asset, part_id=part_id))
        else:
            cells = [(cube_local_bounds_m(world, entity)["min"], world["cell_size_m"])]
        for corner, size in cells:
            if lattice:
                center = tuple(value + size / 2 for value in rotate_cube_corner(axes, corner, size))
            else:
                center = rotate_vector(axes, tuple(value + size / 2 for value in corner))
            cubes.append((tuple(x + delta for x, delta in zip(center, shift)),
                          entity["id"] in selected, size, matrix))
    projections = ((view, _project(cubes, origin, view, width, height, world["cell_size_m"])) for view in views)
    if layout == "sheet":
        return [_render_sheet(cubes, list(projections), width, height)]
    return [_image(view, width, height, _render(cubes, frame, width, height), camera=frame[0])
            for view, frame in projections]
