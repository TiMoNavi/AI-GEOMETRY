"""Replay task 10 on a disposable copy, write the posed GLB and print its evidence."""

import argparse
from base64 import b64decode
from contextlib import closing
from hashlib import sha256
from io import BytesIO
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from shapely import Polygon
import trimesh

from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.importers.gltf import MODEL_ROOT
from angrid.geometry.assets.source_mesh import GLTF_Y_UP_TO_Z_UP
from angrid.core.rotation import IDENTITY, rotation_matrix
from angrid.core.world import read_json
from experiments.observation.platform_recursive_document import SOURCE, call


MOVER, FIXTURE = "B001", "B002"
OUTPUT = Path(__file__).resolve().parents[2] / ".angrid/previews/B-docked.glb"


def scene_meshes(source):
    scene = trimesh.load_scene(BytesIO(source), file_type="glb", resolver={},
                               merge_primitives=True, skip_materials=True, process=False)
    meshes = {}
    for node in (MOVER, FIXTURE):
        transform, mesh_name = scene.graph[node]
        mesh = scene.geometry[mesh_name].copy()
        mesh.apply_transform(GLTF_Y_UP_TO_Z_UP @ transform)
        meshes[node] = mesh
    return meshes


def instantiate_pair(session, path):
    imported = call(session, "import_model", {"source_path": str(path), "part_ids": [MOVER, FIXTURE],
                                              "voxel_size_m": .2})
    shift = [-imported["source"]["source_to_asset"][i] for i in (3, 7, 11)]
    call(session, "instantiate_geometry_asset", {"base_version": session.world["version"],
         "entity_id": MOVER, "asset_ref": imported["asset_ref"], "translation_m": shift})
    call(session, "geometry-extract-part", {"base_version": session.world["version"], "entity_id": MOVER,
         "part_id": FIXTURE, "new_entity_id": FIXTURE})
    return shift, imported["asset_ref"]


def horizontal_section(session, z):
    section = call(session, "geometry-measure-section",
                   {"entity_id": MOVER, "part_id": MOVER, "plane_point_m": [0, 0, z],
                    "plane_normal": [0, 0, 1], "coordinate_space": "world"})
    return section_polygons(section, z)


def section_polygons(section, z):
    if not section["complete_for_section"] or any(c["nesting_depth"] != 0 for c in section["contours"]):
        raise ValueError(f"Unresolved or non-simple interface section at {z} m")
    loops, evidence = [], []
    for contour in section["contours"]:
        vertices = contour["points_m"]
        polygon = Polygon([point[:2] for point in vertices])
        vertices = {tuple(p) for p in vertices}
        faces = sorted({f for s in section["segments"] if all(tuple(p) in vertices for p in s["points_m"])
                        for f in s["face_ids"]})
        loops.append(polygon)
        evidence.append({"contour_id": contour["contour_id"], "centroid_world_xy_m": list(polygon.centroid.coords[0]),
                         "area_m2": polygon.area, "side_face_ids": faces})
    return loops, {"world_z_m": z, "asset_ref": section["asset_ref"], "search_method": section["search_method"],
                   "visited_nodes": section["visited_nodes"], "triangles_tested": section["triangles_tested"],
                   "section_basis": section["section_coverage_basis"], "contours": evidence}


def body_axis(session, meshes, top_faces):
    # Survey the longest positive-height band without a source vertex event.
    # Its sections must each be a single near-circular material contour.
    levels = np.unique(meshes[MOVER].vertices[:, 2])
    normals = meshes[FIXTURE].face_normals[top_faces]
    if not np.allclose(normals, normals[0], atol=1e-10, rtol=0):
        return {"status": "undetermined", "reason": "top_faces_disagree_on_normal"}
    return measure_body_axis(levels, lambda z: horizontal_section(session, z), normals[0])


def measure_body_axis(levels, section_at, normal):
    band = int(np.argmax(np.diff(levels)))
    low, high = levels[band:band+2]
    samples = []
    for fraction in (.2, .5, .8):
        z = float(low + fraction * (high - low))
        polygons, section = section_at(z)
        if len(polygons) != 1:
            return {"status": "undetermined", "reason": "multiple_body_contours", "world_z_m": z}
        p = polygons[0]
        circularity = 4 * math.pi * p.area / p.length**2
        contour, = section["contours"]
        samples.append({"center_world_m": [*p.centroid.coords[0], z], "area_m2": p.area, "circularity": circularity,
                        "triangles_tested": section["triangles_tested"], "face_ids": contour["side_face_ids"]})
    centers = np.asarray([row["center_world_m"] for row in samples])
    centered = centers - centers.mean(axis=0)
    z = centered[:, 2]
    slope = z @ centered[:, :2] / (z @ z)
    residual = np.linalg.norm(centered[:, :2] - z[:, None]*slope, axis=1).max()
    axis = np.asarray([*slope, 1.])
    axis /= np.linalg.norm(axis)
    angle = math.degrees(math.atan2(np.linalg.norm(np.cross(axis, normal)), np.dot(axis, normal)))
    return {"status": "measured" if min(row["circularity"] for row in samples) >= .99 and residual <= 1e-6
            else "undetermined", "vertex_event_band_m": [float(low), float(high)], "samples": samples,
            "axis_direction": axis.tolist(), "platform_normal": normal.tolist(), "axis_to_normal_deg": angle,
            "max_xy_fit_residual_m": float(residual), "min_circularity_required": .99, "fit_tolerance_m": 1e-6}


def solve(session, source, import_data=None):
    if import_data is None:
        shift, source_asset_ref = instantiate_pair(session, SOURCE)
    else:
        shift, source_asset_ref = import_data
    fixture = next(e for e in session.world["entities"] if e["id"] == FIXTURE)
    openings = call(session, "geometry-analyze-recesses", {"asset_ref": fixture["geometry_ref"], "part_id": FIXTURE})
    if not openings["complete"] or not openings["recesses"]:
        raise ValueError("Target rim classification incomplete or empty")
    pockets = openings["recesses"]
    meshes = scene_meshes(source)
    moving = meshes[MOVER]
    # Between successive vertex levels, surface intersections meet the same faces.
    # A higher downward horizontal face supplies a possible support height.
    bottom, next_level = np.unique(moving.vertices[:, 2])[:2]
    support_faces = np.flatnonzero(np.all(moving.triangles[:, :, 2] == next_level, axis=1)
                                   & (moving.face_normals[:, 2] < 0)).tolist()
    top = openings["top_z_m"] + shift[2]
    if not support_faces or bottom <= top:
        raise ValueError("The lowest event band lacks a high, initially separated bearing surface")
    slices = [horizontal_section(session, float(bottom + fraction * (next_level - bottom))) for fraction in (.25, .75)]
    loops, section = slices[0]
    matched = call(session, "geometry-match-planar-landmarks", {
        "source_xy_m": [list(p.centroid.coords[0]) for p in loops],
        "target_xy_m": [[p["entrance_center_m"][i] + shift[i] for i in (0, 1)] for p in pockets],
        "rms_tolerance_m": 1e-5})
    if not matched["candidates_complete"] or len(matched["candidates"]) != 1:
        raise ValueError("Additional feature evidence is needed to choose one pose")
    fit, = matched["candidates"]
    if not fit["rotation_determined"]:
        raise ValueError("Landmarks leave rotation undetermined")
    pivot, delta = np.array(fit["pivot_xy_m"]), np.array(fit["pivot_delta_xy_m"])
    export = call(session, "model-export-posed-glb", {"asset_ref": source_asset_ref, "root_names": [MOVER],
                  "pivot_m": [*pivot.tolist(), float(next_level)], "axis": "z", "angle_deg": fit["rotation_deg"],
                  "translation_m": [*delta.tolist(), float(top - next_level)]})
    posed = b64decode(export.pop("content_base64"), validate=True)
    if sha256(posed).hexdigest() != export["sha256"] or sha256(source).hexdigest() != export["source_sha256"]:
        raise ValueError("GLB export digest mismatch")
    transform = np.asarray(export["transform_m"])
    rotation = transform[:2, :2]
    # Each slice is inside a slab with no source vertex events. Re-associate
    # the same side faces at both heights; contour order is local to a slice.
    pairs = []
    for i, j in enumerate(fit["target_indices"]):
        pocket = pockets[j]
        rim = Polygon(np.array(pocket["opening_loop_m"])[:, :2] + shift[:2])
        clearance_by_slice = []
        source_faces = section["contours"][i]["side_face_ids"]
        for polygons, evidence in slices:
            same = [poly for poly, contour in zip(polygons, evidence["contours"])
                    if contour["side_face_ids"] == source_faces]
            if len(same) != 1:
                raise ValueError("Could not trace the same side faces between the sampled sections")
            moved = Polygon(np.asarray(same[0].exterior.coords) @ rotation.T + transform[:2, 3])
            if not rim.contains(moved):
                raise ValueError("Matched contour is outside its paired rim")
            clearance_by_slice.append(rim.boundary.distance(moved.boundary))
        tip = float(bottom + transform[2, 3])
        floor = pocket["floor_z_m"] + shift[2]
        pairs.append({"source_contour_id": section["contours"][i]["contour_id"], "pocket_id": pocket["id"],
                      "rim_world_xyz_m": (np.array(pocket["entrance_center_m"]) + shift).tolist(),
                      "opening_loop_m": (np.asarray(pocket["opening_loop_m"]) + shift).tolist(),
                      "rim_area_m2": pocket["opening_area_m2"], "rim_depth_m": pocket["depth_m"],
                      "lateral_clearances_at_sections_m": clearance_by_slice,
                      "end_tip_to_floor_z_gap_m": tip - floor, "end_insertion_depth_m": top - tip,
                      "wall_face_ids": pocket["wall_face_ids"], "floor_face_ids": pocket["floor_face_ids"],
                      "boundary_leaves": pocket["boundary_leaves"]})
    return posed, {"sections": [evidence for _, evidence in slices], "registration": matched, "pairs": pairs,
                       "pose_export": export, "axis_before": body_axis(session, meshes, openings["top_faces"]),
                       "bearing_source_face_ids": support_faces, "platform_top_face_ids": openings["top_faces"],
                       "initial_separation_z_m": bottom - top,
                       "support_initial_z_m": float(next_level), "fixture_top_z_m": top,
                       "horizontal_distance_m": float(np.linalg.norm(delta)),
                       "horizontal_bearing_deg_from_x": math.degrees(math.atan2(delta[1], delta[0])),
                       "displacement_z_m": float(transform[2, 3]), "final_world_transform": transform.tolist()}


def replay_world_edits(session, report, original, posed):
    fit, = report["registration"]["candidates"]
    initial = call(session, "state_read", {"step": session.head})
    initial_entities = {e["id"]: e for e in initial["world"]["entities"]}
    local_vertices = original[MOVER].vertices - initial_entities[MOVER]["translation_m"]
    pivot = [*fit["pivot_xy_m"], report["support_initial_z_m"]]
    operations = [
        ("geometry-rotate", {"pivot_m": pivot, "axis": "z", "angle_deg": fit["rotation_deg"]}),
        ("translate", {"unit": "m", "delta": [*fit["pivot_delta_xy_m"], 0.]}),
        ("translate", {"unit": "m", "delta": [0., 0., report["displacement_z_m"]]}),
    ]
    history = []
    for name, args in operations:
        args.update(ids=[MOVER], base_version=session.world["version"])
        call(session, name, args)
        state = call(session, "state_read", {"step": session.head})
        entities = {e["id"]: e for e in state["world"]["entities"]}
        moving = entities[MOVER]
        if entities[FIXTURE] != initial_entities[FIXTURE] or moving["geometry_ref"] != initial_entities[MOVER]["geometry_ref"]:
            raise ValueError("History changed fixture or moving source geometry")
        axes = rotation_matrix(moving.get("rotation_axes", IDENTITY))
        vertices = local_vertices @ np.asarray(axes).T + moving["translation_m"]
        history.append({"tool": name, "args": args, "step": state["step"], "world_version": state["world_version"],
                        "revision": session.revision, "format_version": state["world"]["format_version"],
                        "rotation": axes, "translation_m": moving["translation_m"],
                        "moving_bounds_world_m": [vertices.min(axis=0).tolist(), vertices.max(axis=0).tolist()]})
    exported = scene_meshes(posed)
    deviation = float(np.max(np.linalg.norm(vertices - exported[MOVER].vertices, axis=1)))
    if deviation > .001:
        raise ValueError("Scene history and exported whole-object placement disagree by more than 1 mm")
    return {"initial_step": initial["step"], "initial_world_version": initial["world_version"],
            "initial_entities": list(initial_entities.values()), "edits": history,
            "max_vertex_error_vs_glb_m": deviation, "tolerance_m": .001}


def replay(output):
    original_path = MODEL_ROOT / SOURCE
    if output.resolve() == original_path.resolve():
        raise ValueError("Choose a separate file for the posed copy")
    source = original_path.read_bytes()
    with closing(Session(read_json(EMPTY_WORLD))) as session:
        posed, report = solve(session, source)
        original = scene_meshes(source)
        report["world_history"] = replay_world_edits(session, report, original, posed)
    transform = np.asarray(report["final_world_transform"])
    with TemporaryDirectory(dir=MODEL_ROOT) as directory:
        path = Path(directory) / "posed.glb"
        path.write_bytes(posed)
        readback = scene_meshes(path.read_bytes())
        if not np.array_equal(original[FIXTURE].triangles, readback[FIXTURE].triangles):
            raise ValueError("Fixture moved on GLB readback")
        expected = trimesh.transform_points(original[MOVER].vertices, transform)
        error = float(np.max(np.linalg.norm(expected - readback[MOVER].vertices, axis=1)))
        if error > 1e-10 or not np.array_equal(original[MOVER].faces, readback[MOVER].faces):
            raise ValueError("Moving geometry failed whole-mesh readback")
        with closing(Session(read_json(EMPTY_WORLD))) as session:
            instantiate_pair(session, path)
            dz = float(transform[2, 3])
            report["axis_after_readback"] = body_axis(session, readback, report["platform_top_face_ids"])
            sweep = call(session, "motion-check-translation", {
                "moving_entity_id": MOVER, "fixed_entity_id": FIXTURE,
                "start_offset_m": [0, 0, -dz], "displacement_m": [0, 0, dz]})
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(posed)
    witness = sweep["support_witness"] or {}
    bearing_faces_match = (witness.get("moving_face_id") in report["bearing_source_face_ids"]
                           and witness.get("fixed_face_id") in report["platform_top_face_ids"])
    inserted = all(p["end_tip_to_floor_z_gap_m"] >= 0 and p["end_insertion_depth_m"] > 0 for p in report["pairs"])
    axes = [report["axis_before"], report["axis_after_readback"]]
    angle_tolerance = 1e-5
    axes_measured = all(a["status"] == "measured" for a in axes)
    upright = axes_measured and all(a["axis_to_normal_deg"] <= angle_tolerance for a in axes)
    verdict = "undetermined"
    if not inserted or (axes_measured and not upright) or sweep["penetration"] is True or sweep["end_support_contact"] is False:
        verdict = "fail"
    elif upright and sweep["complete"] and sweep["penetration"] is False and bearing_faces_match:
        verdict = "pass"
    report.update(verdict=verdict, bearing_faces_match=bearing_faces_match, axis_tolerance_deg=angle_tolerance,
                  source_sha256=sha256(source).hexdigest(), posed_sha256=sha256(posed).hexdigest(),
                  output=str(output), moving_faces=len(readback[MOVER].faces), fixed_faces=len(readback[FIXTURE].faces),
                  max_moving_vertex_readback_error_m=error, motion=sweep)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    print(json.dumps(replay(parser.parse_args().output), ensure_ascii=False, indent=2))
