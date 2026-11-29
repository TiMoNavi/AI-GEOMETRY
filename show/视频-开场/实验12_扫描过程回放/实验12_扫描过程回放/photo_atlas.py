"""Bake a bounded photo atlas onto a replay mesh, following PhotoTextures.swift."""

from __future__ import annotations

import json
import math
from pathlib import Path
import zlib

import numpy as np
from PIL import Image


def _pose(values, world_to_room):
    return world_to_room @ np.asarray(values, dtype=np.float64).reshape(4, 4, order="F")


def _preview(path):
    data = path.read_bytes()
    end = data.index(b"end_header\n") + len(b"end_header\n")
    header = data[:end].decode("ascii")
    vertex_count = int(header.split("element vertex ", 1)[1].splitlines()[0])
    face_count = int(header.split("element face ", 1)[1].splitlines()[0])
    vertex_type = np.dtype([("data", "<f4", 6), ("color", "u1", 3)])
    face_type = np.dtype([("count", "u1"), ("indices", "<u4", 3)])
    vertices = np.frombuffer(data, vertex_type, vertex_count, end)
    faces = np.frombuffer(data, face_type, face_count,
                          end + vertex_count * vertex_type.itemsize)
    return vertices["data"][:, :3], vertices["data"][:, 3:], faces["indices"]


def _depth(bundle, frame):
    raw = (bundle / frame["file"]).read_bytes()
    if frame["file"].endswith(".f16z"):
        raw = zlib.decompress(raw, -15)
    depth = np.frombuffer(raw, dtype="<f2").reshape(frame["height"], frame["width"])
    confidence = np.frombuffer((bundle / frame["confidence"]).read_bytes(),
                               dtype=np.uint8).reshape(frame["height"], frame["width"])
    return depth, confidence


def bake_photo_atlas(preview: Path, bundle: Path, frames: list, room_index: int,
                     world_to_room: np.ndarray, max_photos: int = 128):
    """Choose one unobstructed source photo per triangle and write atlas + UVs."""
    listing = bundle / "photos/photos.json"
    if not listing.is_file():
        return None
    photos = [photo for photo in json.loads(listing.read_text(encoding="utf-8"))
              if photo.get("room") == room_index and
              (bundle / photo["file"]).is_file()]
    if not photos:
        return None
    photos.sort(key=lambda photo: photo["timestamp"])
    if len(photos) > max_photos:
        photos = [photos[i] for i in np.linspace(0, len(photos) - 1,
                                                max_photos, dtype=np.int64)]
    positions, vertex_normals, indices = _preview(preview)
    corners = positions[indices]
    centers = corners.mean(axis=1)
    normals = vertex_normals[indices].mean(axis=1)
    face_count = len(indices)
    winner = np.full(face_count, -1, dtype=np.int32)
    best = np.zeros(face_count, dtype=np.float32)
    frame_times = np.asarray([frame["timestamp"] for frame in frames])
    depth_cache = {}

    for photo_number, photo in enumerate(photos):
        pose = _pose(photo["transform"], world_to_room)
        local = (corners - pose[:3, 3]) @ pose[:3, :3]
        distance = -local[:, :, 2]
        valid = np.all((distance > 0.20) & (distance < 6), axis=1)
        k = photo["intrinsics"]
        safe_distance = np.maximum(distance, 0.05)
        u = local[:, :, 0] * k[0] / safe_distance + k[6]
        v = k[7] - local[:, :, 1] * k[4] / safe_distance
        width, height = photo["width"], photo["height"]
        valid &= np.all((u > width * .02) & (u < width * .98) &
                        (v > height * .02) & (v < height * .98), axis=1)
        to_camera = pose[:3, 3] - centers
        camera_distance = np.linalg.norm(to_camera, axis=1)
        facing = np.sum(normals * to_camera, axis=1) / np.maximum(
            np.linalg.norm(normals, axis=1) * camera_distance, 1e-8)
        valid &= facing > .12
        edge = np.minimum.reduce((u, width - u, v, height - v)).min(axis=1)
        edge = np.clip(edge / (.12 * min(width, height)), 0, 1)
        sharpness = 1 / (1 + max(0, photo.get("blurPixels", 1)))
        quality = k[0] * facing / np.maximum(camera_distance, .2) * sharpness * (.1 + .9 * edge)
        candidates = np.flatnonzero(valid & (quality > best))
        if not len(candidates):
            continue
        nearest = int(np.argmin(np.abs(frame_times - photo["timestamp"])))
        frame = frames[nearest]
        if nearest not in depth_cache:
            depth_cache[nearest] = _depth(bundle, frame)
        depth, confidence = depth_cache[nearest]
        frame_pose = _pose(frame["transform"], world_to_room)
        samples = np.concatenate((corners[candidates], centers[candidates, None, :]), axis=1)
        depth_local = (samples - frame_pose[:3, 3]) @ frame_pose[:3, :3]
        z = -depth_local[:, :, 2]
        dk = frame["intrinsics"]
        safe_z = np.maximum(z, .05)
        du = np.rint(depth_local[:, :, 0] * dk[0] / safe_z + dk[6]).astype(np.int32)
        dv = np.rint(dk[7] - depth_local[:, :, 1] * dk[4] / safe_z).astype(np.int32)
        inside = np.all((z > .15) & (du >= 1) & (du < frame["width"] - 1) &
                        (dv >= 1) & (dv < frame["height"] - 1), axis=1)
        if not np.any(inside):
            continue
        candidates = candidates[inside]
        z, du, dv = z[inside], du[inside], dv[inside]
        measured = depth[dv, du]
        reliable = confidence[dv, du] >= 1
        seen = np.all(reliable & np.isfinite(measured) & (measured > 0), axis=1)
        seen &= np.all(z <= measured + .08 + .03 * measured, axis=1)
        candidates = candidates[seen]
        winner[candidates] = photo_number
        best[candidates] = quality[candidates]

    used_photos = np.unique(winner[winner >= 0])
    if not len(used_photos):
        return None
    tile_width, tile_height = 320, 240
    columns = min(16, math.ceil(math.sqrt(len(used_photos) + 1)))
    rows = math.ceil((len(used_photos) + 1) / columns)
    atlas = Image.new("RGB", (columns * tile_width, rows * tile_height), "#ffffff")
    tiles = {}
    for tile, photo_number in enumerate(used_photos):
        photo = photos[int(photo_number)]
        with Image.open(bundle / photo["file"]) as image:
            resized = image.convert("RGB").resize((tile_width, tile_height),
                                                     Image.Resampling.LANCZOS)
        atlas.paste(resized, ((tile % columns) * tile_width,
                              (tile // columns) * tile_height))
        tiles[int(photo_number)] = tile
    fallback = len(used_photos)
    uv = np.empty((face_count, 3, 2), dtype="<f4")
    fallback_u = ((fallback % columns) + .5) / columns
    fallback_v = 1 - ((fallback // columns) + .5) / rows
    uv[:, :, 0], uv[:, :, 1] = fallback_u, fallback_v
    for photo_number, tile in tiles.items():
        selected = np.flatnonzero(winner == photo_number)
        photo = photos[photo_number]
        pose = _pose(photo["transform"], world_to_room)
        local = (corners[selected] - pose[:3, 3]) @ pose[:3, :3]
        d = np.maximum(-local[:, :, 2], .05)
        k = photo["intrinsics"]
        u = local[:, :, 0] * k[0] / d + k[6]
        v = k[7] - local[:, :, 1] * k[4] / d
        su = np.clip(u / photo["width"], 1 / tile_width, 1 - 1 / tile_width)
        sv = np.clip(v / photo["height"], 1 / tile_height, 1 - 1 / tile_height)
        uv[selected, :, 0] = ((tile % columns) + su) / columns
        uv[selected, :, 1] = 1 - ((tile // columns) + sv) / rows

    atlas_path = preview.with_name(preview.stem + "-atlas.jpg")
    uv_path = preview.with_name(preview.stem + "-uv.bin")
    mask_path = preview.with_name(preview.stem + "-photo-mask.bin")
    atlas.save(atlas_path, quality=88, subsampling=0, optimize=True)
    uv.tofile(uv_path)
    (winner >= 0).astype(np.uint8).tofile(mask_path)
    return {"atlas": atlas_path, "uv": uv_path, "mask": mask_path,
            "photos": len(used_photos), "faces": int(np.sum(winner >= 0)),
            "size": atlas.size}
