"""Recompute the contest docking task through indexed Session tools in a fresh project."""

import argparse
from base64 import b64decode
from contextlib import closing
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
from time import perf_counter

import numpy as np
from shapely import Polygon

from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.world import read_json
from angrid.importers.gltf import MODEL_ROOT
from angrid.geometry.spatial.triangle_contact import triangle_contact
from experiments.assembly.contest_docking import measure_body_axis, scene_meshes, section_polygons
from experiments.observation.platform_recursive_document import SOURCE, call


def run(output, pitch=.2):
    calls = []
    with closing(Session(read_json(EMPTY_WORLD))) as session:
        def invoke(name, args, *, indexed=False):
            start = perf_counter()
            value = call(session, name, args, "复核原始模型的三销配合、连续下降和最终承托。")
            reads = value.get("geometry_reads", {})
            calls.append({"tool": name, "args": args, "elapsed_s": perf_counter() - start, "reads": reads})
            if indexed and (not reads or reads["source_blob_reads"] or reads["source_scene_decodes"]
                            or reads["source_part_mesh_loads"]):
                raise ValueError(f"{name} did not verify zero source reads")
            return value

        imported = {}
        for name in ("B001", "B002"):
            asset = invoke("import_model", {"source_path": SOURCE, "part_ids": [name], "voxel_size_m": pitch})
            shift = [-asset["source"]["source_to_asset"][i] for i in (3, 7, 11)]
            invoke("instantiate_geometry_asset", {"entity_id": name, "asset_ref": asset["asset_ref"],
                   "translation_m": shift, "base_version": session.world["version"]})
            imported[name] = shift

        def read_levels(name):
            result = invoke("geometry-survey-surface-levels", {"entity_id": name, "part_id": name,
                            "surface_policy": "indexed_only"}, indexed=True)
            if not result["complete"]:
                raise ValueError(result["stop_reason"])
            return result["levels"]

        mobile, fixed = read_levels("B001"), read_levels("B002")
        foot = mobile[0]
        bearing = next(row for row in mobile[1:] if row["negative_face_ids"])
        top = fixed[-1]
        floor = next(row for row in reversed(fixed[:-1]) if row["positive_face_ids"])
        low_z, bearing_z = [r["level_m"] + imported["B001"][2] for r in (foot, bearing)]
        floor_z, top_z = [r["level_m"] + imported["B002"][2] for r in (floor, top)]
        dz = top_z - bearing_z
        if not floor_z < low_z + dz < top_z < low_z:
            raise ValueError("measured vertical separation and engagement depths are incompatible")
        wall_z = (floor_z + top_z) / 2

        def match(z):
            result = invoke("geometry-match-section-contours", {
                "moving_entity_id": "B001", "moving_part_id": "B001", "moving_section_z_m": z,
                "fixed_entity_id": "B002", "fixed_part_id": "B002", "fixed_section_z_m": wall_z,
                "rms_tolerance_m": .001, "min_clearance_m": .001}, indexed=True)
            if not result["candidates_complete"] or result["accepted_count"] != 1:
                raise ValueError(f"registration unresolved: {result}")
            return result["candidates"][0]

        fit = match(low_z + .25 * (bearing_z - low_z))
        check = match(low_z + .75 * (bearing_z - low_z))
        if (abs(fit["rotation_deg"] - check["rotation_deg"]) > 1e-4
                or np.linalg.norm(np.array(fit["pivot_delta_xy_m"]) - check["pivot_delta_xy_m"]) > .001):
            raise ValueError("independent axial sections disagree on pose")
        pivot = [*fit["pivot_xy_m"], bearing_z]
        shift_xy = fit["pivot_delta_xy_m"]

        def section(z):
            result = invoke("geometry-measure-section", {"entity_id": "B001", "part_id": "B001",
                            "plane_point_m": [0, 0, z], "plane_normal": [0, 0, 1],
                            "coordinate_space": "world", "surface_policy": "indexed_only"}, indexed=True)
            return section_polygons(result, z)

        # The platform's positive horizontal faces and the body's cylindrical
        # band determine their actual world axes before/after the rigid move.
        heights = np.array([r["level_m"] + imported["B001"][2] for r in mobile])
        platform_normal = np.array([0., 0., 1.])
        initial_axis = measure_body_axis(heights, section, platform_normal)
        invoke("geometry-rotate", {"ids": ["B001"], "axis": "z", "pivot_m": pivot,
               "angle_deg": fit["rotation_deg"], "base_version": session.world["version"]})
        invoke("translate", {"ids": ["B001"], "unit": "m", "delta": [*shift_xy, 0],
               "base_version": session.world["version"]})
        sweep_args = {"moving_entity_id": "B001", "fixed_entity_id": "B002", "displacement_m": [0, 0, dz],
                      "surface_policy": "indexed_only", "max_cells": 1000000, "triangle_budget": 1000000}
        sweep = invoke("motion-check-translation", sweep_args, indexed=True)
        support = sweep.get("support_witness") or {}
        if (not sweep["complete"] or sweep["penetration"] is not False or not sweep["end_support_contact"]
                or sweep["first_boundary_contact_t_exact"] != "1"
                or support.get("moving_face_id") not in bearing["negative_face_ids"]
                or support.get("fixed_face_id") not in top["positive_face_ids"]):
            raise ValueError("incomplete full-path or support certificate")
        offset = 2 * max(p["clearance_m"] for p in fit["pairs"])
        control = invoke("motion-check-translation", {**sweep_args, "start_offset_m": [offset, 0, 0]}, indexed=True)
        if control["penetration"] is not True:
            raise ValueError("the offset control failed to detect interference")
        invoke("translate", {"ids": ["B001"], "unit": "m", "delta": [0, 0, dz],
               "base_version": session.world["version"]})
        final_axis = measure_body_axis(heights + dz, section, platform_normal)
        if any(a["status"] != "measured" or a["axis_to_normal_deg"] > 1e-5 for a in (initial_axis, final_axis)):
            raise ValueError("vertical body axis not confirmed")
        export = invoke("model-export-geometry", {"entity_ids": ["B001", "B002"], "surface": "indexed",
                        "mode": "parts", "verify_mesh": True}, indexed=True)
        raw = b64decode(export["content_base64"], validate=True)

    original_bytes = (MODEL_ROOT / SOURCE).read_bytes()
    original, final = scene_meshes(original_bytes), scene_meshes(raw)
    a = np.radians(fit["rotation_deg"])
    rotation = np.array([[np.cos(a), -np.sin(a)], [np.sin(a), np.cos(a)]])
    moved = original["B001"].triangles.copy()
    moved[:, :, :2] = (moved[:, :, :2] - pivot[:2]) @ rotation.T + pivot[:2] + np.array(shift_xy)
    moved[:, :, 2] += dz
    moving_error = float(np.max(np.linalg.norm(final["B001"].triangles - moved, axis=2)))
    fixed_error = float(np.max(np.linalg.norm(final["B002"].triangles - original["B002"].triangles, axis=2)))
    if max(moving_error, fixed_error) > .001:
        raise ValueError("exported source triangles differ from rigidly transformed input")
    triangles = [final[name].triangles[support[key]] for name, key in
                 (("B001", "moving_face_id"), ("B002", "fixed_face_id"))]
    exact = [tuple(tuple(map(Fraction, p)) for p in triangle) for triangle in triangles]
    dimension, polygon, _ = triangle_contact(*exact)
    if dimension != 2:
        raise ValueError("decoded GLB lost the verified positive-area support contact")
    export_contact_area = Polygon([[float(x), float(y)] for x, y, _ in polygon]).area
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(raw)
    report = {"verdict": "pass", "source": SOURCE, "source_sha256": sha256(original_bytes).hexdigest(),
              "output": output.name, "sha256": sha256(output.read_bytes()).hexdigest(), "pitch_m": pitch,
              "pivot_world_m": pivot, "post_rotation_translation_m": [*shift_xy, dz],
              "horizontal_distance_m": float(np.linalg.norm(shift_xy)), "fit": fit, "second_section_fit": check,
              "engagement_depth_m": top_z - (low_z + dz), "tip_to_floor_m": low_z + dz - floor_z,
              "axis_error_deg": [initial_axis["axis_to_normal_deg"], final_axis["axis_to_normal_deg"]],
              "sweep": sweep, "support_witness_area_m2": Polygon([p[:2] for p in support["polygon_m"]]).area,
              "offset_control_m": offset, "offset_control": control, "export_moving_vertex_error_m": moving_error,
              "export_fixed_vertex_error_m": fixed_error, "decoded_glb_support_area_m2": export_contact_area,
              "export_triangle_counts": {k: len(v.faces) for k, v in final.items()},
              "calls": calls}
    output.with_suffix(".json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    report = run(args.output)
    print(report["verdict"], report["sha256"])
