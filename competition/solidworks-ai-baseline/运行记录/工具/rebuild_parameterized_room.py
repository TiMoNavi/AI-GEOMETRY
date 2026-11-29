#!/usr/bin/env python
"""Regenerate room meshes for Task 06 from a width parameter and window shape."""

from __future__ import annotations

import hashlib
import argparse
import json
import math
from pathlib import Path

import cadquery as cq
import numpy as np
import trimesh


LEFT_INNER_X = 4.6
ORIGINAL_WIDTH = 4.8
ROOM_DEPTH = 4.0
WALL_HEIGHT = 3.0
WALL_THICKNESS = 0.2
WINDOW_AREA = 1.4 * 1.4
WINDOW_CENTER_Y = 1.6
WINDOW_FRAME_WIDTH = 0.06


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def scene_mesh(scene: trimesh.Scene, node: str) -> trimesh.Trimesh:
    transform, geometry_name = scene.graph[node]
    mesh = scene.geometry[geometry_name].copy()
    mesh.apply_transform(transform)
    mesh.merge_vertices(digits_vertex=6)
    mesh.remove_unreferenced_vertices()
    mesh.fix_normals(multibody=True)
    return mesh


def tessellate(shape: cq.Shape) -> trimesh.Trimesh:
    vertices, faces = shape.tessellate(0.005, 0.1)
    mesh = trimesh.Trimesh(
        vertices=np.asarray([[point.x, point.y, point.z] for point in vertices]),
        faces=np.asarray(faces, dtype=np.int64),
        process=True,
    )
    mesh.merge_vertices(digits_vertex=6)
    mesh.remove_unreferenced_vertices()
    mesh.fix_normals(multibody=True)
    return mesh


def back_wall(width: float, window_shape: str, center_x: float) -> trimesh.Trimesh:
    outer_left_x = LEFT_INNER_X - WALL_THICKNESS
    outer_right_x = LEFT_INNER_X + width + WALL_THICKNESS
    wall = (
        cq.Workplane("XY")
        .box(outer_right_x - outer_left_x, WALL_HEIGHT, WALL_THICKNESS, centered=(False, False, False))
        .translate((outer_left_x, 0.0, -2.2))
    )
    cutter = cq.Workplane("XY").workplane(offset=-2.21)
    if window_shape == "square":
        cutter = cutter.center(center_x, WINDOW_CENTER_Y).rect(1.4, 1.4).extrude(0.22)
    else:
        radius = math.sqrt(WINDOW_AREA / math.pi)
        cutter = cutter.center(center_x, WINDOW_CENTER_Y).circle(radius).extrude(0.22)
    return tessellate(wall.cut(cutter).val())


def circular_window_parts(center_x: float) -> tuple[trimesh.Trimesh, trimesh.Trimesh]:
    opening_radius = math.sqrt(WINDOW_AREA / math.pi)
    frame_outer_radius = opening_radius

    frame = (
        cq.Workplane("XY")
        .center(center_x, WINDOW_CENTER_Y)
        .circle(opening_radius)
        .circle(frame_outer_radius - WINDOW_FRAME_WIDTH)
        .extrude(0.24)
        .translate((0.0, 0.0, -2.22))
    )
    glass = (
        cq.Workplane("XY")
        .center(center_x, WINDOW_CENTER_Y)
        .circle(frame_outer_radius - WINDOW_FRAME_WIDTH)
        .extrude(0.02)
        .translate((0.0, 0.0, -2.11))
    )
    return tessellate(frame.val()), tessellate(glass.val())


def build_room(scene: trimesh.Scene, width: float, window_shape: str) -> tuple[list[trimesh.Trimesh], dict[str, object]]:
    delta = width - ORIGINAL_WIDTH
    center_x = LEFT_INNER_X + width / 2.0
    meshes = []
    component_bounds = []

    for node in sorted(scene.graph.nodes_geometry):
        if not node.startswith("C"):
            continue
        if node == "C003":
            mesh = back_wall(width, window_shape, center_x)
        elif node == "C001":
            mesh = scene_mesh(scene, node)
            mesh.vertices[:, 0] = LEFT_INNER_X + (mesh.vertices[:, 0] - LEFT_INNER_X) * (width / ORIGINAL_WIDTH)
        elif node == "C004" or node in {"C030", "C031"}:
            mesh = scene_mesh(scene, node)
            mesh.apply_translation([delta, 0.0, 0.0])
        elif window_shape == "circle" and node in {"C020", "C021"}:
            continue
        else:
            mesh = scene_mesh(scene, node)
            if window_shape == "square" and node in {"C020", "C021"}:
                mesh.apply_translation([delta / 2.0, 0.0, 0.0])

        component_bounds.append({"source_node": node, "bounds_m": mesh.bounds.tolist()})
        meshes.append(mesh)

    if window_shape == "circle":
        frame, glass = circular_window_parts(center_x)
        component_bounds.extend([
            {"generated_component": "circular_frame", "bounds_m": frame.bounds.tolist()},
            {"generated_component": "circular_glass", "bounds_m": glass.bounds.tolist()},
        ])
        meshes.extend([frame, glass])

    parameters = {
        "net_width_m": width,
        "net_depth_m": ROOM_DEPTH,
        "wall_height_m": WALL_HEIGHT,
        "wall_thickness_m": WALL_THICKNESS,
        "left_inner_wall_x_m": LEFT_INNER_X,
        "right_inner_wall_x_m": LEFT_INNER_X + width,
        "window_shape": window_shape,
        "window_area_m2": WINDOW_AREA,
        "window_center_x_m": center_x,
        "window_center_y_m": WINDOW_CENTER_Y,
        "window_opening_radius_m": math.sqrt(WINDOW_AREA / math.pi) if window_shape == "circle" else None,
        "window_frame_width_m": WINDOW_FRAME_WIDTH if window_shape == "circle" else None,
        "components": component_bounds,
    }
    return meshes, parameters


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output_dir", type=Path)
    parser.add_argument("--width", action="append", type=float, help="net room width in metres, repeatable")
    parser.add_argument("--window-shape", choices=("square", "circle"), default="circle")
    args = parser.parse_args()
    source = args.input.resolve()
    output_dir = args.output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    scene = trimesh.load(source, force="scene")
    if scene.units != "meters":
        raise ValueError(f"Expected metre units, got {scene.units!r}")

    widths = args.width or [6.0, 5.4]
    cases = [(width, args.window_shape) for width in widths]
    if args.width is None:
        cases.insert(0, (6.0, "square"))
    reports = []
    for width, window_shape in cases:
        meshes, parameters = build_room(scene, width, window_shape)
        millimetre_meshes = [mesh.copy() for mesh in meshes]
        for mesh in millimetre_meshes:
            mesh.apply_scale(1000.0)
        combined = trimesh.util.concatenate(millimetre_meshes)
        filename = f"Room_width_{width:.1f}_{window_shape}_window_mm.stl"
        output = output_dir / filename
        output.write_bytes(trimesh.exchange.stl.export_stl(combined))
        reports.append({
            "parameters": parameters,
            "output_path": str(output),
            "output_sha256": sha256(output),
            "output_bounds_mm": combined.bounds.tolist(),
            "output_face_count": len(combined.faces),
        })

    report = {
        "source_path": str(source),
        "source_sha256": sha256(source),
        "source_units": scene.units,
        "source_up_axis": "Y",
        "parameter_relationships": {
            "right_inner_wall_x": "4.6 + net_width_m",
            "window_center_x": "4.6 + net_width_m / 2",
            "square_opening_area_m2": WINDOW_AREA,
            "equal_area_circle_radius_m": math.sqrt(WINDOW_AREA / math.pi),
        },
        "model_cases": reports,
    }
    report_path = output_dir / "Task_06_parameterized_room_report.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
