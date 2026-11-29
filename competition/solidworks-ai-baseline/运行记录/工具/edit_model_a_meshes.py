#!/usr/bin/env python
"""Create the two Task 07 edits from the original Model A GLB geometry."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import numpy as np
import trimesh


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def world_mesh(scene: trimesh.Scene, node: str) -> trimesh.Trimesh:
    transform, geometry_name = scene.graph[node]
    mesh = scene.geometry[geometry_name].copy()
    mesh.apply_transform(transform)
    mesh.merge_vertices(digits_vertex=6)
    mesh.remove_unreferenced_vertices()
    mesh.fix_normals(multibody=True)
    return mesh


def cap_area(mesh: trimesh.Trimesh, height: float) -> float:
    on_plane = np.isclose(mesh.vertices[:, 1], height, atol=1e-8)
    selected_faces = np.all(on_plane[mesh.faces], axis=1)
    return float(mesh.area_faces[selected_faces].sum())


def write_mesh(mesh: trimesh.Trimesh, path: Path) -> dict[str, object]:
    output_mesh = mesh.copy()
    output_mesh.apply_scale(1000.0)
    path.write_bytes(trimesh.exchange.stl.export_stl(output_mesh))
    return {
        "path": str(path.resolve()),
        "sha256": digest(path),
        "bounds_m": mesh.bounds.tolist(),
        "dimensions_m": mesh.extents.tolist(),
        "volume_m3": float(mesh.volume),
        "surface_area_m2": float(mesh.area),
        "vertices": len(mesh.vertices),
        "faces": len(mesh.faces),
        "watertight": bool(mesh.is_watertight),
        "winding_consistent": bool(mesh.is_winding_consistent),
        "duplicate_face_count": int(len(mesh.faces) - len(mesh.unique_faces())),
    }


def main() -> int:
    if len(sys.argv) != 3:
        raise SystemExit("usage: edit_model_a_meshes.py INPUT_GLB OUTPUT_DIR")
    source = Path(sys.argv[1]).resolve()
    output_dir = Path(sys.argv[2]).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    scene = trimesh.load(source, force="scene")
    if scene.units != "meters":
        raise ValueError(f"Expected metre units, got {scene.units!r}")

    cube = world_mesh(scene, "A002")
    original_top = float(cube.bounds[1, 1])
    top_vertices = cube.vertices[:, 1] >= original_top - 1e-7
    cube.vertices[top_vertices, 1] += 0.5
    cube.merge_vertices(digits_vertex=6)
    cube.fix_normals(multibody=True)

    sphere = world_mesh(scene, "A001")
    cut_height = float(sphere.bounds[0, 1] + 0.5)
    cut_sphere = trimesh.intersections.slice_mesh_plane(
        sphere,
        plane_normal=[0.0, 1.0, 0.0],
        plane_origin=[0.0, cut_height, 0.0],
        cap=True,
    )
    if cut_sphere is None:
        raise RuntimeError("Sphere slice did not produce a mesh")
    cut_sphere.merge_vertices(digits_vertex=6)
    cut_sphere.remove_unreferenced_vertices()
    cut_sphere.fix_normals(multibody=True)

    cube_result = write_mesh(cube, output_dir / "Cube_A_top_raised_500mm.stl")
    sphere_result = write_mesh(cut_sphere, output_dir / "Sphere_A_bottom_cut_500mm.stl")
    sphere_result["cut_plane_y_m"] = cut_height
    sphere_result["cut_face_area_m2"] = cap_area(cut_sphere, cut_height)

    report = {
        "source_path": str(source),
        "source_sha256": digest(source),
        "source_units": scene.units,
        "source_up_axis": "Y",
        "conversion_to_stl": "Coordinates are scaled from metres to millimetres.",
        "cube_edit": "Raised the original top face 0.5 m along +Y while keeping the bottom fixed.",
        "cube": cube_result,
        "sphere_edit": "Removed the portion below 0.5 m above the original lowest point and capped the cut plane.",
        "sphere": sphere_result,
    }
    report_path = output_dir / "Task_07_mesh_edit_report.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
