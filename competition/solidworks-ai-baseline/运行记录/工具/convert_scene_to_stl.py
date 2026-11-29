#!/usr/bin/env python
"""Convert selected GLB scene geometry to a millimetre-coordinate STL."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path

import trimesh


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def rotate_y(mesh: trimesh.Trimesh, angle_degrees: float, pivot_x: float, pivot_z: float) -> None:
    angle = math.radians(angle_degrees)
    cosine = math.cos(angle)
    sine = math.sin(angle)
    matrix = trimesh.transformations.rotation_matrix(angle, [0.0, 1.0, 0.0])
    matrix[0, 3] = pivot_x - cosine * pivot_x - sine * pivot_z
    matrix[2, 3] = pivot_z + sine * pivot_x - cosine * pivot_z
    mesh.apply_transform(matrix)


def parse_translation(value: str) -> tuple[str, tuple[float, float, float]]:
    node, coordinates = value.split(":", 1)
    vector = tuple(float(item) for item in coordinates.split(","))
    if len(vector) != 3:
        raise argparse.ArgumentTypeError("translation must be NODE:DX,DY,DZ")
    return node, vector


def parse_rotation(value: str) -> tuple[str, float, float, float]:
    fields = value.split(":", 1)
    node = fields[0]
    values = tuple(float(item) for item in fields[1].split(","))
    if len(values) != 3:
        raise argparse.ArgumentTypeError("rotation must be NODE:ANGLE_DEG,PIVOT_X,PIVOT_Z")
    return node, values[0], values[1], values[2]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--include-prefix", action="append", default=[])
    parser.add_argument("--exclude-node", action="append", default=[])
    parser.add_argument("--translate", action="append", type=parse_translation, default=[])
    parser.add_argument("--rotate-y", action="append", type=parse_rotation, default=[])
    parser.add_argument("--rotate-all-y", help="Rotate every selected component by ANGLE_DEG,PIVOT_X,PIVOT_Z")
    parser.add_argument("--assume-meters", action="store_true", help="Use when the source lacks unit metadata but the official source specification states metres.")
    parser.add_argument("--anonymous-identifiers", action="store_true")
    args = parser.parse_args()

    scene = trimesh.load(args.input, force="scene")
    if scene.units != "meters" and not (scene.units is None and args.assume_meters):
        raise ValueError(f"Expected metre units, got {scene.units!r}")

    translations = dict(args.translate)
    rotations = {node: (angle, pivot_x, pivot_z) for node, angle, pivot_x, pivot_z in args.rotate_y}
    global_rotation = tuple(float(item) for item in args.rotate_all_y.split(",")) if args.rotate_all_y else None
    if global_rotation is not None and len(global_rotation) != 3:
        raise ValueError("--rotate-all-y must be ANGLE_DEG,PIVOT_X,PIVOT_Z")
    excluded = set(args.exclude_node)
    selected_nodes = []
    meshes = []
    component_reports = []

    for node in sorted(scene.graph.nodes_geometry):
        if node in excluded:
            continue
        if args.include_prefix and not any(node.startswith(prefix) for prefix in args.include_prefix):
            continue

        transform, geometry_name = scene.graph[node]
        mesh = scene.geometry[geometry_name].copy()
        mesh.apply_transform(transform)
        if global_rotation is not None:
            rotate_y(mesh, global_rotation[0], global_rotation[1], global_rotation[2])
        if node in rotations:
            angle, pivot_x, pivot_z = rotations[node]
            rotate_y(mesh, angle, pivot_x, pivot_z)
        if node in translations:
            mesh.apply_translation(translations[node])

        mesh.merge_vertices(digits_vertex=6)
        mesh.remove_unreferenced_vertices()
        source_bounds = mesh.bounds.tolist()
        mesh.apply_scale(1000.0)
        meshes.append(mesh)
        selected_nodes.append(node)

        if args.anonymous_identifiers:
            component_reports.append({
                "identifier": f"component_{len(component_reports) + 1:03d}",
                "bounds_m": source_bounds,
                "vertices": len(mesh.vertices),
                "faces": len(mesh.faces),
            })
        else:
            component_reports.append({
                "node": node,
                "geometry": geometry_name,
                "bounds_m": source_bounds,
                "vertices": len(mesh.vertices),
                "faces": len(mesh.faces),
            })

    if not meshes:
        raise ValueError("No geometry matched the selection")

    combined = trimesh.util.concatenate(meshes)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(trimesh.exchange.stl.export_stl(combined))
    report = {
        "source_path": str(args.input.resolve()),
        "source_sha256": sha256(args.input),
        "source_format": args.input.suffix.lower(),
        "source_units": scene.units or ("meters (explicitly assumed from official model specification)" if args.assume_meters else scene.units),
        "source_up_axis": "Y",
        "selected_component_count": len(meshes),
        "component_geometry": component_reports,
        "conversion": "Applied scene transforms and requested rigid transforms in metres, then scaled coordinates by 1000 for millimetre-coordinate binary STL.",
        "output_path": str(args.output.resolve()),
        "output_sha256": sha256(args.output),
        "output_bounds_mm": combined.bounds.tolist(),
        "output_face_count": len(combined.faces),
        "output_unit_scale": "1 STL coordinate unit = 1 mm",
        "semantic_names_used": not args.anonymous_identifiers,
    }
    report_path = args.output.with_suffix(".conversion.json")
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps({"report_path": str(report_path.resolve()), **report}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
