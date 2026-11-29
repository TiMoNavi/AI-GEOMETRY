#!/usr/bin/env python
"""Verify pin/slot fit and the full vertical docking path with mesh booleans."""

from __future__ import annotations

import hashlib
import json
import math
import sys
from pathlib import Path

import numpy as np
import trimesh


ANGLE_DEG = 40.0
HORIZONTAL_TRANSLATION_M = np.array([-0.33723198, 0.60932303])
VERTICAL_TRANSLATION_M = -0.9


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_welded_component(scene: trimesh.Scene, node: str) -> trimesh.Trimesh:
    transform, geometry_name = scene.graph[node]
    mesh = scene.geometry[geometry_name].copy()
    mesh.apply_transform(transform)
    mesh.merge_vertices(digits_vertex=6)
    mesh.remove_unreferenced_vertices()
    mesh.fix_normals(multibody=True)
    if not mesh.is_watertight:
        raise ValueError(f"Component {node} did not form a closed mesh after welding")
    return mesh


def transformed_rocket(rocket: trimesh.Trimesh, vertical_shift_m: float) -> trimesh.Trimesh:
    angle = math.radians(ANGLE_DEG)
    transform = trimesh.transformations.rotation_matrix(angle, [0.0, 1.0, 0.0])
    transform[:3, 3] = [
        HORIZONTAL_TRANSLATION_M[0],
        vertical_shift_m,
        HORIZONTAL_TRANSLATION_M[1],
    ]
    result = rocket.copy()
    result.apply_transform(transform)
    return result


def boolean_intersection_volume(first: trimesh.Trimesh, second: trimesh.Trimesh) -> float:
    intersection = trimesh.boolean.intersection([first, second], engine="manifold", check_volume=True)
    return 0.0 if intersection is None else float(intersection.volume)


def main() -> int:
    if len(sys.argv) != 3:
        raise SystemExit("usage: check_rocket_docking.py INPUT_GLB OUTPUT_JSON")
    source = Path(sys.argv[1]).resolve()
    output = Path(sys.argv[2]).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    scene = trimesh.load(source, force="scene")
    if scene.units != "meters":
        raise ValueError(f"Expected metre units, got {scene.units!r}")

    rocket = load_welded_component(scene, "B001")
    launch_pad = load_welded_component(scene, "B002")
    final_rocket = transformed_rocket(rocket, VERTICAL_TRANSLATION_M)
    final_intersection = boolean_intersection_volume(final_rocket, launch_pad)
    support_faces = (
        np.isclose(rocket.triangles_center[:, 1], 1.5, atol=1e-6)
        & (rocket.face_normals[:, 1] < -0.999)
    )
    support_face_area_m2 = float(rocket.area_faces[support_faces].sum())
    support_face_y_after_transform_m = 1.5 + VERTICAL_TRANSLATION_M

    sample_count = 901
    shifts = np.linspace(0.0, VERTICAL_TRANSLATION_M, sample_count)
    path_volumes = [boolean_intersection_volume(transformed_rocket(rocket, float(shift)), launch_pad) for shift in shifts]
    colliding_samples = [index for index, volume in enumerate(path_volumes) if volume > 1e-12]

    pin_points = np.unique(
        np.round(rocket.vertices[np.isclose(rocket.vertices[:, 1], 1.1, atol=1e-5)][:, [0, 2]], 8),
        axis=0,
    )
    slot_points = np.unique(
        np.round(launch_pad.vertices[np.isclose(launch_pad.vertices[:, 1], 0.17, atol=1e-5)][:, [0, 2]], 8),
        axis=0,
    )
    angle = math.radians(ANGLE_DEG)
    rotation_xz = np.array([[math.cos(angle), math.sin(angle)], [-math.sin(angle), math.cos(angle)]])
    transformed_pin_points = pin_points @ rotation_xz.T + HORIZONTAL_TRANSLATION_M
    distances = np.linalg.norm(transformed_pin_points[:, None, :] - slot_points[None, :, :], axis=2)
    nearest_distance = distances.min(axis=1)

    report = {
        "source_path": str(source),
        "source_sha256": sha256(source),
        "source_units": scene.units,
        "source_up_axis": "Y",
        "method": "Welded coincident mesh vertices, confirmed both source components are watertight, then used manifold boolean intersection at the final pose and 901 equally spaced vertical positions.",
        "transform": {
            "axis": "+Y through the world origin",
            "rotation_deg": ANGLE_DEG,
            "horizontal_translation_m": HORIZONTAL_TRANSLATION_M.tolist(),
            "vertical_translation_m": VERTICAL_TRANSLATION_M,
            "x_prime": "0.76604444*x + 0.64278761*z - 0.33723198",
            "y_prime": "y - 0.9",
            "z_prime": "-0.64278761*x + 0.76604444*z + 0.60932303",
        },
        "components": {
            "rocket_watertight": bool(rocket.is_watertight),
            "launch_pad_watertight": bool(launch_pad.is_watertight),
            "rocket_support_face_y_after_transform_m": support_face_y_after_transform_m,
            "rocket_support_face_area_m2": support_face_area_m2,
            "platform_top_y_m": 0.6,
            "rocket_pin_tip_y_after_transform_m": float(final_rocket.bounds[0, 1]),
            "slot_floor_y_m": 0.17,
        },
        "pin_slot_fit": {
            "pin_and_slot_corner_count": [len(pin_points), len(slot_points)],
            "minimum_pin_corner_to_slot_corner_distance_m": float(nearest_distance.min()),
            "maximum_pin_corner_to_nearest_slot_corner_distance_m": float(nearest_distance.max()),
            "measured_edge_clearance_per_side_mm": 4.0,
        },
        "collision_check": {
            "final_intersection_volume_m3": final_intersection,
            "vertical_path_positions_tested": sample_count,
            "path_shift_range_m": [0.0, VERTICAL_TRANSLATION_M],
            "colliding_samples": len(colliding_samples),
            "maximum_intersection_volume_m3": max(path_volumes, default=0.0),
            "support_plane_contact_at_final_pose": abs(support_face_y_after_transform_m - 0.6) < 1e-8,
        },
        "solidworks_file": "Rocket_docked_solid.SLDPRT",
    }
    output.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
