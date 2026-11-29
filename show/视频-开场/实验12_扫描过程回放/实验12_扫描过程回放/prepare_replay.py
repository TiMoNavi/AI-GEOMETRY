#!/usr/bin/env python3
"""Build a time-indexed, colored point cloud from a House Capture room bundle.

This is a progressive RGB-D surface visualization, not trained 3D Gaussian
Splatting. Output goes under experiment/.private and stays local to this Mac.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import tempfile
import zlib
import zipfile

import numpy as np
from PIL import Image


EXPERIMENT = Path(__file__).resolve().parents[1]
WORKSPACE = EXPERIMENT.parents[1]
DEFAULT_SOURCE = WORKSPACE / "reference/3d-model-anything/data/captures-in/iphone-second-scan-raw"
DEFAULT_ROOM = EXPERIMENT / ".private/office-2/converted.json"


def locate_bundle(source: Path) -> Path:
    if (source / "depth/frames.json").is_file():
        return source
    matches = list(source.rglob("depth/frames.json"))
    if len(matches) != 1:
        raise ValueError(f"Expected one depth/frames.json under {source}, found {len(matches)}")
    return matches[0].parents[1]


def room_transform(path: Path | None):
    if path is None:
        return np.eye(4), None, None, None
    room = json.loads(path.read_text(encoding="utf-8"))
    transform = np.asarray(room["transform"]["worldToRoom"], dtype=np.float64).reshape(4, 4, order="F")
    polygon = room.get("polygon")
    bounds = None
    if polygon and room.get("walls"):
        footprint = np.asarray(polygon, dtype=np.float64)
        lower = np.array([footprint[:, 0].min() - 0.15, -0.15, footprint[:, 1].min() - 0.15])
        upper = np.array([footprint[:, 0].max() + 0.15,
                          max(wall["height"] for wall in room["walls"]) + 0.15,
                          footprint[:, 1].max() + 0.15])
        bounds = lower, upper
    return transform, polygon, bounds, room


def relative_pose(transform, world_to_room):
    camera_to_world = np.asarray(transform, dtype=np.float64).reshape(4, 4, order="F")
    return (world_to_room @ camera_to_world).astype(np.float32)


def project_frame(bundle, frame, world_to_room, stride, max_depth, min_confidence):
    width, height = frame["width"], frame["height"]
    raw = (bundle / frame["file"]).read_bytes()
    if frame["file"].endswith(".f16z"):
        raw = zlib.decompress(raw, -15)
    depth = np.frombuffer(raw, dtype="<f2").reshape(height, width)[::stride, ::stride].astype(np.float32)
    confidence = np.frombuffer((bundle / frame["confidence"]).read_bytes(), dtype=np.uint8)
    confidence = confidence.reshape(height, width)[::stride, ::stride]
    valid = np.isfinite(depth) & (depth > 0) & (depth < max_depth) & (confidence >= min_confidence)
    rows, cols = np.nonzero(valid)
    if not len(rows):
        return np.empty((0, 3), np.float32), np.empty((0, 3), np.uint8)
    u, v = cols * stride, rows * stride
    z = depth[valid]
    k = frame["intrinsics"]
    camera = np.column_stack(((u - k[6]) * z / k[0], -(v - k[7]) * z / k[4], -z))
    pose = relative_pose(frame["transform"], world_to_room)
    points = (camera @ pose[:3, :3].T + pose[:3, 3]).astype(np.float32)

    if not frame.get("rgb") or not (bundle / frame["rgb"]).is_file():
        colors = np.tile(np.array([142, 180, 178], np.uint8), (len(points), 1))
    else:
        image = np.asarray(Image.open(bundle / frame["rgb"]).convert("RGB"))
        ck = frame.get("rgbIntrinsics")
        if ck:
            color_u = np.rint((u - k[6]) * ck[0] / k[0] + ck[6]).astype(np.int32)
            color_v = np.rint((v - k[7]) * ck[4] / k[4] + ck[7]).astype(np.int32)
        else:
            color_u = np.rint(u * image.shape[1] / width).astype(np.int32)
            color_v = np.rint(v * image.shape[0] / height).astype(np.int32)
        colors = image[np.clip(color_v, 0, image.shape[0] - 1),
                       np.clip(color_u, 0, image.shape[1] - 1)]
    return points, colors


def cluster_preview(xyz, normals, colors, triangles, face_limit):
    """Preserve connected faces while reducing the preview triangle count."""
    used, local = np.unique(triangles.reshape(-1), return_inverse=True)
    points, shades, directions = xyz[used], colors[used], normals[used]
    cell = 0.04
    while True:
        _, cluster = np.unique(np.floor(points / cell).astype(np.int32),
                               axis=0, return_inverse=True)
        counts = np.bincount(cluster).astype(np.float64)
        position = np.column_stack([
            np.bincount(cluster, weights=points[:, axis]) / counts for axis in range(3)])
        normal = np.column_stack([
            np.bincount(cluster, weights=directions[:, axis]) / counts for axis in range(3)])
        normal /= np.maximum(np.linalg.norm(normal, axis=1)[:, None], 1e-8)
        color = np.column_stack([
            np.bincount(cluster, weights=shades[:, axis]) / counts for axis in range(3)])
        color = np.clip(np.rint(color), 0, 255).astype(np.uint8)
        faces = cluster[local].reshape(-1, 3)
        faces = faces[np.all(np.diff(np.sort(faces, axis=1), axis=1) != 0, axis=1)]
        _, first = np.unique(np.sort(faces, axis=1), axis=0, return_index=True)
        faces = faces[np.sort(first)]
        if len(faces) <= face_limit or cell >= 0.16:
            return position, normal, color, faces
        cell *= 1.25


def first_seen_in_depth_cone(face_points, face_normals, bundle, frames, world_to_room,
                             max_depth, min_confidence, duration):
    """Check all triangle corners and center, as in VertexColorBaker's visibility test."""
    centers = face_points.mean(axis=1)
    samples = np.concatenate((face_points, centers[:, None, :]), axis=1)
    normals = face_normals.mean(axis=1)
    first_seen = np.full(len(centers), duration + 0.001, dtype=np.float32)
    t0 = frames[0]["timestamp"]
    for frame in frames:
        waiting = np.flatnonzero(first_seen > duration)
        if not len(waiting):
            break
        pose = relative_pose(frame["transform"], world_to_room)
        camera = (samples[waiting] - pose[:3, 3]) @ pose[:3, :3]
        distance = -camera[:, :, 2]
        to_camera = pose[:3, 3] - centers[waiting]
        facing = np.sum(normals[waiting] * to_camera, axis=1) / np.maximum(
            np.linalg.norm(normals[waiting], axis=1) *
            np.linalg.norm(to_camera, axis=1), 1e-8)
        valid = np.all((distance > 0.15) & (distance < max_depth), axis=1)
        valid &= facing > 0.12
        k = frame["intrinsics"]
        safe_distance = np.maximum(distance, 0.05)
        u = np.rint(camera[:, :, 0] * k[0] / safe_distance + k[6]).astype(np.int32)
        v = np.rint(k[7] - camera[:, :, 1] * k[4] / safe_distance).astype(np.int32)
        width, height = frame["width"], frame["height"]
        valid &= np.all((u >= 2) & (u < width - 2) &
                        (v >= 2) & (v < height - 2), axis=1)
        if not np.any(valid):
            continue
        indices = waiting[valid]
        raw = (bundle / frame["file"]).read_bytes()
        if frame["file"].endswith(".f16z"):
            raw = zlib.decompress(raw, -15)
        depth = np.frombuffer(raw, dtype="<f2").reshape(height, width)
        confidence = np.frombuffer((bundle / frame["confidence"]).read_bytes(),
                                   dtype=np.uint8).reshape(height, width)
        measured = depth[v[valid], u[valid]]
        trusted = confidence[v[valid], u[valid]] >= min_confidence
        hit = np.all(trusted & np.isfinite(measured) & (measured > 0), axis=1)
        hit &= np.all(distance[valid] <= measured + 0.06 + 0.03 * measured, axis=1)
        hit &= np.abs(distance[valid, 3] - measured[:, 3]) <= 0.12 + 0.03 * distance[valid, 3]
        first_seen[indices[hit]] = frame["timestamp"] - t0
    return first_seen


def mesh_preview(source: Path, destination: Path, face_limit: int, bounds=None,
                 transform=None, capture=None, duration=None, coherent=False,
                 color_evidence=None) -> int:
    """Make a colored PLY preview with optional depth-frustum reveal timing.

    Accept both House Capture's float PLY and Open3D's double PLY. The original
    mesh remains untouched; the smaller preview uses WebGL-friendly floats.
    """
    data = source.read_bytes()
    end = data.index(b"end_header\n") + len(b"end_header\n")
    header = data[:end].decode("ascii")
    if "format binary_little_endian 1.0" not in header:
        raise ValueError(f"Unsupported mesh format: {source}")
    scalar_types = {"float": "<f4", "double": "<f8", "uchar": "u1",
                    "char": "i1", "ushort": "<u2", "uint": "<u4"}
    vertex_part = header.split("element vertex ", 1)[1].split("element face ", 1)[0]
    face_part = header.split("element face ", 1)[1].split("end_header", 1)[0]
    vertex_count = int(vertex_part.splitlines()[0])
    face_count = int(face_part.splitlines()[0])
    vertex_fields = []
    for line in vertex_part.splitlines()[1:]:
        if line.startswith("property "):
            _, type_name, name = line.split()
            vertex_fields.append((name, scalar_types[type_name]))
    vertex_dtype = np.dtype(vertex_fields)
    face_fields = [('count', 'u1'), ('indices', '<u4', 3)]
    for line in face_part.splitlines()[1:]:
        if line.startswith("property list "):
            if line != "property list uchar uint vertex_indices":
                raise ValueError(f"Unsupported face indices in {source}")
        elif line.startswith("property "):
            _, type_name, name = line.split()
            face_fields.append((name, scalar_types[type_name]))
    face_dtype = np.dtype(face_fields)
    required = {"x", "y", "z", "nx", "ny", "nz", "red", "green", "blue"}
    if not required.issubset(vertex_dtype.names):
        raise ValueError(f"Missing mesh coordinates or color: {source}")
    offset = end + vertex_count * vertex_dtype.itemsize
    if offset + face_count * face_dtype.itemsize != len(data):
        raise ValueError(f"Unsupported mesh face layout: {source}")
    vertices = np.frombuffer(data, vertex_dtype, vertex_count, end)
    faces = np.frombuffer(data, face_dtype, face_count, offset)
    if np.any(faces['count'] != 3):
        raise ValueError(f"Non-triangle faces in {source}")
    xyz = np.column_stack([vertices[name] for name in ("x", "y", "z")])
    normals = np.column_stack([vertices[name] for name in ("nx", "ny", "nz")])
    if transform is not None:
        xyz = xyz @ transform[:3, :3].T + transform[:3, 3]
        normals = normals @ transform[:3, :3].T
    candidates = np.arange(face_count)
    if 'inroom' in vertex_dtype.names:
        in_room = np.any(vertices['inroom'][faces['indices']] > 0, axis=1)
        if np.any(in_room):
            candidates = np.flatnonzero(in_room)
    if bounds is not None:
        lower, upper = bounds
        centers = xyz[faces['indices'][candidates]].mean(axis=1)
        candidates = candidates[np.all((centers >= lower) & (centers <= upper), axis=1)]
    if not len(candidates):
        raise ValueError(f"No mesh faces inside the selected room: {source}")
    triangles = faces['indices']
    colors = np.column_stack([vertices[name] for name in ("red", "green", "blue")])
    if coherent:
        xyz, normals, colors, triangles = cluster_preview(
            xyz, normals, colors, triangles[candidates], face_limit)
        chosen = np.arange(len(triangles))
    else:
        chosen = candidates[np.linspace(0, len(candidates) - 1,
                                        min(face_limit, len(candidates)), dtype=np.int64)]
    destination.parent.mkdir(parents=True, exist_ok=True)
    if capture is not None:
        face_points = xyz[triangles[chosen]]
        face_normals = normals[triangles[chosen]]
        bundle, frames, world_to_room, max_depth, min_confidence = capture
        first_seen = first_seen_in_depth_cone(
            face_points, face_normals, bundle, frames, world_to_room,
            max_depth, min_confidence, duration)
        sequence = np.argsort(first_seen, kind='stable')
        chosen = chosen[sequence]
        first_seen[sequence].tofile(destination.with_name(destination.stem + '-first-seen.bin'))
    used, remapped = np.unique(triangles[chosen].reshape(-1), return_inverse=True)
    preview_dtype = np.dtype([('data', '<f4', 6), ('color', 'u1', 3)])
    preview_vertices = np.empty(len(used), dtype=preview_dtype)
    preview_vertices['data'] = np.column_stack((xyz[used], normals[used]))
    preview_vertices['color'] = colors[used]
    if color_evidence is not None and np.max(colors.std(axis=0)) < 12:
        # Some offline TSDF exporters integrate geometry with NoColor and paint
        # a constant tint. Bake nearby RGB-D observations into this web preview.
        from scipy.spatial import cKDTree
        evidence_positions, evidence_colors = color_evidence
        if len(evidence_positions):
            distance, nearest = cKDTree(evidence_positions).query(
                xyz[used], k=8, distance_upper_bound=0.10, workers=-1)
            valid = np.isfinite(distance)
            weight = np.where(valid, 1 / np.maximum(distance + 0.01, 0.01)**2, 0)
            sampled = evidence_colors[np.minimum(nearest, len(evidence_positions) - 1)]
            total = weight.sum(axis=1)
            colored = total > 0
            weighted = (sampled.astype(np.float64) * weight[:, :, None]).sum(axis=1)
            preview_vertices['color'][colored] = np.clip(
                np.rint(weighted[colored] / total[colored, None]), 0, 255).astype(np.uint8)
    preview_face_dtype = np.dtype([('count', 'u1'), ('indices', '<u4', 3)])
    subset = np.empty(len(chosen), dtype=preview_face_dtype)
    subset['count'] = 3
    subset['indices'] = remapped.reshape(-1, 3).astype(np.uint32)
    new_header = ("ply\nformat binary_little_endian 1.0\n"
                  "comment Experiment 12 preview; source mesh preserved separately\n"
                  f"element vertex {len(used)}\n"
                  "property float x\nproperty float y\nproperty float z\n"
                  "property float nx\nproperty float ny\nproperty float nz\n"
                  "property uchar red\nproperty uchar green\nproperty uchar blue\n"
                  f"element face {len(chosen)}\n"
                  "property list uchar uint vertex_indices\nend_header\n")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(new_header.encode('ascii') + preview_vertices.tobytes() + subset.tobytes())
    return len(chosen)


def prepare(source, output, room_json, room_index, voxel_size, stride, max_depth, min_confidence):
    bundle = locate_bundle(source)
    frames = json.loads((bundle / "depth/frames.json").read_text(encoding="utf-8"))
    if not frames:
        manifest_path = bundle / "manifest.json"
        label = ""
        if manifest_path.is_file():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            rooms = manifest.get("rooms", [])
            if len(rooms) == 1:
                room = rooms[0]
                label = f" ({room.get('name', 'room')} / room {room.get('index', '?')})"
        raise ValueError("This room export" + label + " has no RGB-D frames. "
                         "Select the room that contains the scan, or use its full session folder.")
    room_index = frames[0]["room"] if room_index is None else room_index
    frames = sorted((frame for frame in frames if frame["room"] == room_index),
                    key=lambda frame: frame["timestamp"])
    if not frames:
        raise ValueError(f"No frames for room {room_index}")
    world_to_room, polygon, bounds, room = room_transform(room_json)
    t0 = frames[0]["timestamp"]
    output.mkdir(parents=True, exist_ok=True)
    images = output / "frames"
    images.mkdir(exist_ok=True)
    voxels = {}
    timeline = []
    for number, frame in enumerate(frames):
        points, colors = project_frame(bundle, frame, world_to_room, stride, max_depth, min_confidence)
        if bounds is not None:
            lower, upper = bounds
            inside = np.all((points >= lower) & (points < upper), axis=1)
            points, colors = points[inside], colors[inside]
        indices = np.floor(points / voxel_size).astype(np.int32)
        if len(indices):
            _, first = np.unique(indices, axis=0, return_index=True)
            for i in first:
                key = tuple(int(n) for n in indices[i])
                if key not in voxels:
                    voxels[key] = (colors[i], float(frame["timestamp"] - t0))
        rgb = None
        if frame.get("rgb") and (bundle / frame["rgb"]).is_file():
            rgb = "frames/" + f"{number:05d}.jpg"
            shutil.copyfile(bundle / frame["rgb"], output / rgb)
        timeline.append({
            "t": round(frame["timestamp"] - t0, 4),
            "pose": relative_pose(frame["transform"], world_to_room).flatten(order="F").tolist(),
            "rgb": rgb,
            "rgbIntrinsics": frame.get("rgbIntrinsics"),
        })

    positions = np.asarray([(np.asarray(key) + 0.5) * voxel_size for key in voxels], np.float32)
    colors = np.asarray([entry[0] for entry in voxels.values()], np.uint8)
    times = np.asarray([entry[1] for entry in voxels.values()], np.float32)
    order = np.argsort(times, kind="stable")
    positions[order].tofile(output / "positions.bin")
    colors[order].tofile(output / "colors.bin")
    times[order].tofile(output / "first_seen.bin")

    replay_file = bundle / "depth/replay.json"
    poses = []
    events = []
    if replay_file.is_file():
        replay = json.loads(replay_file.read_text(encoding="utf-8"))
        poses = [{"t": round(item["timestamp"] - t0, 4),
                  "pose": relative_pose(item["transform"], world_to_room).flatten(order="F").tolist(),
                  "tracking": item["tracking"]}
                 for item in replay.get("poses", []) if item["room"] == room_index and item["timestamp"] >= t0]
        events = [{"t": round(item["timestamp"] - t0, 4), "name": item["name"]}
                  for item in replay.get("events", []) if item["room"] == room_index and item["timestamp"] >= t0]
    if not poses:
        poses = [{"t": item["t"], "pose": item["pose"], "tracking": "normal"} for item in timeline]

    layer_assets = {}
    layer_sources = {}
    preview_faces = {}
    photo_atlas_report = None
    if room_json:
        for name, relative, limit in (("lidar", "mesh-voxels/raw-room.ply", 60000),
                                      ("tsdf", "reference-depth/scan_room.ply", 100000)):
            path = room_json.parent / relative
            if path.is_file():
                preview = output / "mesh-previews" / f"{name}.ply"
                preview_faces[name] = mesh_preview(
                    path, preview, limit, bounds,
                    capture=(bundle, frames, world_to_room, max_depth, min_confidence)
                    if name == 'tsdf' else None,
                    duration=timeline[-1]['t'], coherent=True,
                    color_evidence=(positions[order], colors[order]) if name == 'tsdf' else None)
                layer_assets[name] = os.path.relpath(preview, output).replace(os.sep, "/")
                if name == 'tsdf':
                    first_seen_path = preview.with_name(preview.stem + '-first-seen.bin')
                    layer_assets['tsdfFirstSeen'] = os.path.relpath(first_seen_path, output).replace(os.sep, "/")
                    from photo_atlas import bake_photo_atlas
                    baked = bake_photo_atlas(preview, bundle, frames, room_index, world_to_room)
                    if baked:
                        for key, asset in (("tsdfAtlas", "atlas"), ("tsdfUVs", "uv"),
                                           ("tsdfPhotoMask", "mask")):
                            layer_assets[key] = os.path.relpath(baked[asset], output).replace(os.sep, "/")
                        photo_atlas_report = {key: baked[key] for key in ("photos", "faces", "size")}
                layer_sources[name] = os.path.relpath(path, output).replace(os.sep, "/")
    raw_lidar = bundle / "mesh" / f"room-{room_index}.ply"
    if "lidar" not in layer_assets and raw_lidar.is_file():
        preview = output / "mesh-previews" / "lidar.ply"
        preview_faces["lidar"] = mesh_preview(raw_lidar, preview, 60000, bounds,
                                               world_to_room if room_json else None,
                                               coherent=True)
        layer_assets["lidar"] = os.path.relpath(preview, output).replace(os.sep, "/")
        layer_sources["lidar"] = f"bundle:mesh/room-{room_index}.ply"
    metadata = {
        "format": "progressive-rgbd-replay/1",
        "source": bundle.name,
        "room": room_index,
        "duration": timeline[-1]["t"],
        "frameCount": len(timeline),
        "pointCount": len(times),
        "voxelSizeM": voxel_size,
        "coordinateSystem": "room-local ARKit: metres, +Y up" if room_json else "ARKit session: metres, +Y up",
        "roomPolygon": polygon,
        "roomPlan": {"walls": room.get("walls", []), "objects": room.get("objects", [])} if room else None,
        "layerAssets": layer_assets,
        "layerSources": layer_sources,
        "previewFaces": preview_faces,
        "photoAtlas": photo_atlas_report,
        "frames": timeline,
        "poses": poses,
        "events": events,
        "points": {"positions": "positions.bin", "colors": "colors.bin", "firstSeen": "first_seen.bin"},
    }
    (output / "replay.json").write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8")
    print(f"{len(frames)} RGB-D frames, {len(poses)} poses, {len(times)} first-seen colored voxels -> {output}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE,
                        help="House Capture room folder or Share room ZIP")
    parser.add_argument("--out", type=Path, default=EXPERIMENT / ".private/scan-replay/office-2")
    parser.add_argument("--room-json", type=Path,
                        help="Optional converted room JSON for its worldToRoom transform")
    parser.add_argument("--room-index", type=int)
    parser.add_argument("--voxel-size", type=float, default=0.025)
    parser.add_argument("--pixel-stride", type=int, default=4)
    parser.add_argument("--max-depth", type=float, default=3.5)
    parser.add_argument("--min-confidence", type=int, default=1)
    args = parser.parse_args()
    room_json = args.room_json
    if room_json is None and args.source.resolve() == DEFAULT_SOURCE.resolve():
        room_json = DEFAULT_ROOM
    def run(source):
        prepare(source, args.out, room_json if room_json and room_json.is_file() else None,
                args.room_index, args.voxel_size, args.pixel_stride, args.max_depth,
                args.min_confidence)

    if args.source.is_file():
        if not zipfile.is_zipfile(args.source):
            raise ValueError(f"Expected a room folder or ZIP: {args.source}")
        with tempfile.TemporaryDirectory(prefix="scan-replay-") as staging:
            with zipfile.ZipFile(args.source) as archive:
                if sum(item.file_size for item in archive.infolist()) > 2 * 1024**3:
                    raise ValueError("ZIP expands beyond the 2 GB demo limit")
                for item in archive.infolist():
                    path = PurePosixPath(item.filename)
                    if path.is_absolute() or ".." in path.parts:
                        raise ValueError(f"Unsafe ZIP entry: {item.filename}")
                archive.extractall(staging)
            run(Path(staging))
    else:
        run(args.source)


if __name__ == "__main__":
    main()
