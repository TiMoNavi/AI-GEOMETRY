#!/usr/bin/env python3
"""Fuse a finished room's LiDAR depth frames into a room-local TSDF mesh.

The replay's RGB-D observations remain the source of the time-varying surface.
The finished mesh may be revealed by separately computed camera visibility,
which is a presentation effect rather than live TSDF fusion.
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import zlib

import numpy as np
import open3d as o3d


ARKIT_TO_CV = np.diag([1.0, -1.0, -1.0, 1.0])


def matrix(column_major):
    return np.asarray(column_major, dtype=np.float64).reshape((4, 4), order="F")


def fuse(source: Path, room_json: Path, room_index: int, output: Path,
         voxel: float, max_depth: float, min_confidence: int):
    room = json.loads(room_json.read_text(encoding="utf-8"))
    frames = [frame for frame in json.loads((source / "depth/frames.json").read_text())
              if frame["room"] == room_index]
    if not frames:
        raise ValueError(f"No depth frames for room {room_index}")
    polygon = np.asarray(room["polygon"], dtype=np.float64)
    if polygon.ndim != 2 or polygon.shape[1] != 2 or not len(room["walls"]):
        raise ValueError("A converted RoomPlan floor and walls are required")
    lower = np.array([polygon[:, 0].min() - 0.2, -0.2, polygon[:, 1].min() - 0.2])
    upper = np.array([polygon[:, 0].max() + 0.2,
                      max(wall["height"] for wall in room["walls"]) + 0.2,
                      polygon[:, 1].max() + 0.2])
    resolution = math.ceil(float(np.max(upper - lower)) / voxel)
    length = resolution * voxel
    volume = o3d.pipelines.integration.UniformTSDFVolume(
        length=length, resolution=resolution, sdf_trunc=voxel * 8,
        color_type=o3d.pipelines.integration.TSDFVolumeColorType.NoColor,
        origin=lower)
    world_to_room = matrix(room["transform"]["worldToRoom"])
    print(f"Fusing {len(frames)} room-{room_index} frames into a {resolution}³ "
          f"TSDF at {voxel * 100:.1f} cm; bounds {lower.round(2)} to {upper.round(2)}", flush=True)
    for index, frame in enumerate(frames, 1):
        width, height = frame["width"], frame["height"]
        raw = (source / frame["file"]).read_bytes()
        if frame["file"].endswith(".f16z"):
            raw = zlib.decompress(raw, -15)
        depth = np.frombuffer(raw, dtype="<f2").astype(np.float32).reshape(height, width)
        confidence = np.frombuffer((source / frame["confidence"]).read_bytes(),
                                   dtype=np.uint8).reshape(height, width)
        valid = np.isfinite(depth) & (depth > 0.05) & (depth <= max_depth)
        valid &= confidence >= min_confidence
        depth[~valid] = 0
        intrinsics = np.asarray(frame["intrinsics"], dtype=np.float64).reshape((3, 3), order="F")
        camera_to_room = world_to_room @ matrix(frame["transform"]) @ ARKIT_TO_CV
        camera = o3d.camera.PinholeCameraIntrinsic(
            width, height, intrinsics[0, 0], intrinsics[1, 1],
            intrinsics[0, 2], intrinsics[1, 2])
        rgbd = o3d.geometry.RGBDImage.create_from_color_and_depth(
            o3d.geometry.Image(np.zeros((height, width, 3), dtype=np.uint8)),
            o3d.geometry.Image(depth), depth_scale=1.0,
            depth_trunc=max_depth, convert_rgb_to_intensity=False)
        volume.integrate(rgbd, camera, np.linalg.inv(camera_to_room))
        if index % 100 == 0 or index == len(frames):
            print(f"  {index}/{len(frames)} frames", flush=True)
    mesh = volume.extract_triangle_mesh()
    if not mesh.has_triangles():
        raise RuntimeError("TSDF integration produced no triangles")
    mesh.remove_degenerate_triangles()
    mesh.remove_duplicated_triangles()
    mesh.remove_unreferenced_vertices()
    mesh.compute_vertex_normals()
    mesh.paint_uniform_color([0.72, 0.80, 0.80])
    output.parent.mkdir(parents=True, exist_ok=True)
    if not o3d.io.write_triangle_mesh(str(output), mesh, write_ascii=False):
        raise OSError(f"Could not write TSDF mesh: {output}")
    report = {"source": str(source), "room": room_index, "frames": len(frames),
              "voxelM": voxel, "maxDepthM": max_depth,
              "minConfidence": min_confidence, "vertices": len(mesh.vertices),
              "faces": len(mesh.triangles), "coordinates": "RoomPlan room-local"}
    output.with_suffix(".json").write_text(json.dumps(report, indent=2) + chr(10))
    print(f"TSDF: {len(mesh.vertices):,} vertices, {len(mesh.triangles):,} faces -> {output}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--room-json", type=Path, required=True)
    parser.add_argument("--room-index", type=int, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--voxel", type=float, default=0.05)
    parser.add_argument("--max-depth", type=float, default=3.5)
    parser.add_argument("--min-confidence", type=int, default=1)
    args = parser.parse_args()
    if args.voxel <= 0 or args.max_depth <= 0 or not 0 <= args.min_confidence <= 2:
        parser.error("voxel and max-depth must be positive; confidence must be 0..2")
    fuse(args.source, args.room_json, args.room_index, args.out,
         args.voxel, args.max_depth, args.min_confidence)


if __name__ == "__main__":
    main()
