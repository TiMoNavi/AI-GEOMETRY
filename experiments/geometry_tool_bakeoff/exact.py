"""Run the existing AnGrid recess and indexed section tools on the posed Q10 meshes."""

import argparse
from contextlib import closing, contextmanager
import json
from pathlib import Path
from statistics import median
from time import perf_counter

import numpy as np
from scipy.optimize import linear_sum_assignment
from shapely.geometry import Polygon
import trimesh

from angrid.application.session import Session
from angrid.core.world import new_world
from angrid.geometry.io.glb_voxelization import voxelize_glb
from experiments.jev_recursive.fixture import build_fixture
from experiments.observation.platform_recursive_document import call
from .feature import ANGLES, rotation_z


@contextmanager
def indexed_session(triangles):
    # Same centered mesh, orientation, float32 export, origin and pitch as feature.py.
    xyz = triangles.reshape(-1, 3)
    vertices = np.column_stack((xyz[:, 0], xyz[:, 2], -xyz[:, 1]))
    mesh = trimesh.Trimesh(vertices=vertices, faces=np.arange(len(xyz)).reshape(-1, 3), process=False)
    scene = trimesh.Scene()
    scene.add_geometry(mesh, geom_name="mesh", node_name="object")
    raw = scene.export(file_type="glb")
    pitch = float(np.ptp(xyz, axis=0).max()) / 40
    faces = {}
    asset = voxelize_glb(raw, pitch, preserve_origin=True, surface_faces=faces)
    with closing(Session(new_world())) as session:
        with session.locked_store() as store, store.atomic():
            store.put_geometry_blob(asset["source_blob_ref"], raw)
            store.put_asset(asset["asset_ref"], asset, surface_faces=faces)
        call(session, "instantiate_geometry_asset", {"entity_id": "scene", "asset_ref": asset["asset_ref"],
             "translation_m": [0, 0, 0], "base_version": 0})
        yield session, asset


def query(session, asset, role, method):
    part, = asset["parts"]
    calls = []

    def invoke(tool, **args):
        result = call(session, tool, {"part_id": part["part_id"], **args})
        reads = result["geometry_reads"]
        call_work = {key: reads[key] for key in ("indexed_node_lookups", "manifest_node_records_loaded",
                     "indexed_surface_face_reads", "source_mesh_faces_loaded", "source_scene_decodes")}
        for key in ("triangles_examined", "triangles_tested", "visited_cells", "visited_nodes",
                    "tested_leaf_face_references"):
            if key in result:
                call_work[key] = result[key]
        calls.append({"tool": tool, **call_work})
        return result

    if method == "recess":
        result = invoke("geometry-analyze-recesses", asset_ref=asset["asset_ref"])
        centers = [[*p["entrance_center_m"][:2], (result["top_z_m"] + p["floor_z_m"]) / 2]
                   for p in result["recesses"]]
        return centers, result["complete"], calls

    target = {"entity_id": "scene", "surface_policy": "indexed_only"}
    levels = invoke("geometry-survey-surface-levels", **target)
    if not levels["complete"]:
        return [], False, calls
    events = levels["levels"]
    # Existing Q10 workflow: cut midway between the deck and nearest floor,
    # or midway between the lowest tip and first higher downward support patch.
    if role == "platform":
        far_z = events[-1]["level_m"]
        near = next((row for row in reversed(events[:-1]) if row["positive_face_ids"]), None)
        nesting_depth = 1
    else:
        far_z = events[0]["level_m"]
        near = next((row for row in events[1:] if row["negative_face_ids"]), None)
        nesting_depth = 0
    if near is None:
        return [], False, calls
    z = (far_z + near["level_m"]) / 2
    result = invoke("geometry-measure-section", **target, plane_point_m=[0, 0, z],
                    plane_normal=[0, 0, 1], coordinate_space="asset_local")
    centers = []
    for contour in result["contours"]:
        if contour["closed"] and contour["nesting_depth"] == nesting_depth:
            polygon = Polygon([p[:2] for p in contour["points_m"]])
            centers.append([*polygon.centroid.coords[0], z])
    return centers, result["complete_for_section"], calls


def score(centers, references):
    """One-to-one 3D center matching at the existing contest millimetre scale."""
    distances = np.linalg.norm(np.asarray(centers).reshape(-1, 1, 3) - references[None, :, :], axis=2)
    if not distances.size:
        return {"matched": 0, "returned": len(centers), "reference": len(references), "max_error_m": None}
    valid = distances <= .001
    rows, cols = linear_sum_assignment(np.where(valid, distances, 1.))
    errors = distances[rows, cols][valid[rows, cols]]
    return {"matched": len(errors), "returned": len(centers), "reference": len(references),
            "max_error_m": float(errors.max()) if len(errors) else None}


def evaluate(report, sample):
    # Reconstruct each reference from privately annotated faces, independently of
    # the stored center coordinates or the evaluated methods' opening/section loops.
    # Both types of Q10 feature have a flat lower cap and straight sides.
    report["reference_geometry"] = "area centroid of annotated lowest cap and midpoint of annotated height span"
    for case in report["cases"]:
        role = case["role"]
        triangles = sample.objects[sample.role_ids[role]]
        cap_centers = []
        for ids in sample.features[role].values():
            faces = triangles[sorted(ids)]
            low, high = faces[:, :, 2].min(), faces[:, :, 2].max()
            cap = faces[(faces[:, :, 2] == low).all(axis=1)]
            weights = np.linalg.norm(np.cross(cap[:, 1] - cap[:, 0], cap[:, 2] - cap[:, 0]), axis=1)
            if not weights.sum():
                raise ValueError("Annotated reference lacks a horizontal lower cap")
            xy = np.average(cap.mean(axis=1)[:, :2], axis=0, weights=weights)
            cap_centers.append([*xy, (low + high) / 2])
        references = np.array(cap_centers) @ rotation_z(case["yaw_deg"]).T
        for result in case["methods"].values():
            result["score"] = score(result["centers_m"], references)
    return report


def run(repeats=3, angles=ANGLES):
    sample = build_fixture(17)
    report = {"source_sha256": sample.source_sha256, "seed": 17, "tolerance_m": .001,
              "warmup_per_method": 1, "timed_repeats": repeats, "cases": []}
    for angle in angles:
        rotation = rotation_z(angle)
        for role in ("platform", "rocket"):
            triangles = sample.objects[sample.role_ids[role]] @ rotation.T
            setup_start = perf_counter()
            with indexed_session(triangles) as (session, asset):
                setup_seconds = perf_counter() - setup_start
                methods = ["recess", "indexed_section"] if role == "platform" else ["indexed_section"]
                timings = {method: [] for method in methods}
                observations = {}
                for i in range(repeats + 1):
                    for method in (methods if i % 2 == 0 else reversed(methods)):
                        start = perf_counter()
                        centers, complete, calls = query(session, asset, role, method)
                        elapsed = perf_counter() - start
                        if i:
                            timings[method].append(elapsed)
                            if (centers, complete) != observations[method][:2]:
                                raise ValueError("Geometry outputs changed on repeated invocation")
                        observations[method] = centers, complete, calls
            case = {"role": role, "yaw_deg": angle, "triangle_count": len(triangles),
                    "preparation_seconds": setup_seconds, "methods": {}}
            for method in methods:
                centers, complete, calls = observations[method]
                case["methods"][method] = {"complete": complete, "centers_m": centers,
                    "calls": calls,
                    "seconds": timings[method], "median_seconds": median(timings[method])}
            report["cases"].append(case)
    return evaluate(report, sample)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path(__file__).with_name("exact-results.json"))
    args = parser.parse_args()
    args.out.write_text(json.dumps(run(), ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
