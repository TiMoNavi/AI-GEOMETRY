"""Inspect exposed regions outside an observed cylindrical reference band on a single closed shell.

Run from the repository root with python -m experiments.assembly.contest_appendage_regions.
Two independently anonymized poses are compared to the original after detection.
"""

from contextlib import closing
import json

import numpy as np
import trimesh

from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.importers.gltf import MODEL_ROOT
from angrid.geometry.queries.surface_region_boundary import inspect_surface_region_boundary
from angrid.core.world import read_json
from experiments.contest.anonymous_scene import anonymous_session, prepare
from experiments.assembly.contest_docking import MOVER, SOURCE, section_polygons
from experiments.observation.platform_recursive_document import call


def inspect(tool, asset_ref, entity_id, part_id, tolerance_m=.001):
    target = {"entity_id": entity_id, "part_id": part_id}
    survey = tool("geometry-survey-surface-levels", **target)
    if not survey["complete"]:
        raise ValueError("source vertex event coverage incomplete")
    levels = [r["level_m"] for r in survey["levels"]]
    band = int(np.argmax(np.diff(levels)))
    heights = [levels[band] + f * (levels[band + 1] - levels[band]) for f in (.25, .75)]
    centers, radii, samples = [], [], []
    for height in heights:
        section = tool("geometry-measure-section", **target, coordinate_space="asset_local",
                       plane_point_m=[0, 0, height], plane_normal=[0, 0, 1])
        polygons, sample = section_polygons(section, height)
        if len(polygons) != 1:
            raise ValueError("reference band needs one simple horizontal contour")
        polygon, = polygons
        if 4 * np.pi * polygon.area / polygon.length**2 < .99:
            raise ValueError("reference cross section is not near circular")
        center = np.asarray(polygon.centroid.coords[0])
        centers.append(center)
        radii.append(float(np.linalg.norm(np.asarray(polygon.exterior.coords) - center, axis=1).max()))
        samples.append({"local_z_m": height, "center_xy_m": center.tolist(), "radius_m": radii[-1],
                        "octree_nodes": sample["visited_nodes"], "source_faces_tested": sample["triangles_tested"]})
    if np.linalg.norm(centers[1] - centers[0]) > tolerance_m or np.ptp(radii) > tolerance_m:
        raise ValueError("reference envelope changes across the sampled band")

    selector = {"asset_ref": asset_ref, "part_id": part_id}
    inventory = tool("analyze_geometry_components", **selector)
    if not inventory["complete_for_source_surface"] or inventory["source_component_count"] != 1:
        raise ValueError("experiment requires one complete connected source shell")
    component, = inventory["components"]
    faces, triangles, offset = [], [], 0
    while offset is not None:
        page = tool("analyze_geometry_components", **selector, component_id=component["component_id"],
                    face_limit=256, face_offset=offset, include_triangles=True)["selected_component"]
        faces.extend(page["face_ids"])
        triangles.extend(page["triangles_m"])
        offset = page["next_face_offset"]
    if faces != list(range(inventory["source_triangle_count"])):
        raise ValueError("source faces missing or reordered")
    vertices, indices = np.unique(np.asarray(triangles).reshape(-1, 3), axis=0, return_inverse=True)
    mesh = trimesh.Trimesh(vertices=vertices, faces=indices.reshape(-1, 3), process=False)
    if not mesh.is_volume:
        raise ValueError("experiment requires an oriented closed shell")
    center = np.mean(centers, axis=0)
    radius = max(radii)
    radial = np.linalg.norm(vertices[:, :2] - center, axis=1)
    selected = np.flatnonzero(np.any(radial[mesh.faces] > radius + tolerance_m, axis=1)).tolist()
    if not selected:
        return {"asset_ref": asset_ref, "samples": samples, "regions": []}
    boundary = inspect_surface_region_boundary(mesh, selected)
    if not boundary["complete"]:
        raise ValueError(f"unresolved region boundary: {boundary['issues']}")
    regions = []
    for region in boundary["components"]:
        if region["status"] != "bounded_patch" or len(region["boundary_loops"]) != 1:
            raise ValueError("one simple attachment loop per candidate was expected")
        loop, = region["boundary_loops"]
        ring = np.asarray(loop["vertices_m"])
        residual_xyz = ring - ring.mean(axis=0)
        _, _, basis = np.linalg.svd(residual_xyz)
        pts = vertices[np.unique(mesh.faces[region["face_ids"]])]
        direction = pts[:, :2].mean(axis=0) - center
        direction /= np.linalg.norm(direction)
        tangent = np.array([-direction[1], direction[0]])
        tangential_coordinates = pts[:, :2] @ tangent
        thickness = float(np.ptp(tangential_coordinates))
        extent = float(np.ptp(pts[:, :2] @ direction))
        broad_sides = []
        for sign in (-1, 1):
            ids = np.asarray(region["face_ids"])
            ids = ids[(mesh.face_normals[ids, :2] @ tangent) * sign > np.cos(np.deg2rad(1))]
            if not len(ids):
                raise ValueError("radial protrusion lacks a pair of opposing broad sides")
            side = vertices[np.unique(mesh.faces[ids]), :2] @ tangent
            if np.ptp(side) > tolerance_m:
                raise ValueError("broad-side deviation exceeds planar tolerance")
            broad_sides.append({"face_ids": ids.tolist(), "area_m2": float(mesh.area_faces[ids].sum())})
        face_id = max(region["face_ids"], key=lambda i: mesh.area_faces[i])
        address = leaf_witness(tool, target, [face_id], mesh.triangles_center[face_id])
        # A shared edge generally passes through the interior of a leaf. Try the
        # other edges too if a midpoint lies on a cell plane.
        root_address = None
        for i, edge in enumerate(loop["edges"]):
            midpoint = .5 * (ring[i] + ring[(i+1) % len(ring)])
            ids = [edge["inside_face_id"], edge["outside_face_id"]]
            root_address = leaf_witness(tool, target, ids, midpoint)
            if root_address is not None:
                break
        if address is None or root_address is None:
            raise ValueError("missing positive-area exterior or two-sided root-edge leaf witness")
        regions.append({"id": f"appendage-{len(regions)+1}", "face_ids": region["face_ids"], "area_m2": region["area_m2"],
                        "broad_sides": broad_sides, "thickness_m": thickness, "radial_span_m": extent,
                        "thickness_to_radial_span": thickness / extent, "exposed_face_leaf": address,
                        "root_edge_leaf": root_address,
                        "root_vertices_m": loop["vertices_m"], "root_edges": loop["edges"],
                        "max_root_plane_residual_m": float(np.max(abs(residual_xyz @ basis[-1]))),
                        "root_rms_plane_residual_m": float(np.sqrt(np.mean((residual_xyz @ basis[-1])**2)))})
    return {"asset_ref": asset_ref, "coordinate_space": "asset_local", "samples": samples,
            "tolerance_m": tolerance_m, "event_survey_cells": survey["visited_cells"], "regions": regions}


def leaf_witness(tool, target, face_ids, point):
    address = {"depth": 0, "morton": 0}
    while True:
        view = tool("geometry-observe-cells", **target, **address, levels=1, max_nodes=9)
        if not view["complete"]:
            raise ValueError("incomplete octree observation")
        cell = next(c for c in reversed(view["cells"]) if
                    np.all(point >= c["bounds_m"]["min"]) and np.all(point < c["bounds_m"]["max"]))
        address = {"depth": cell["depth"], "morton": cell["morton"]}
        if cell["state"] != "mixed":
            break
    if cell["state"] != "boundary":
        return None
    offset = 0
    patches = {}
    while offset is not None:
        page = tool("geometry-read-cell-surface", **target, **address, offset=offset)
        for patch in page["patches"]:
            if patch["face_id"] in face_ids and patch["dimension"] == 2:
                patches[patch["face_id"]] = patch["vertices_m"]
        if all(f in patches for f in face_ids):
            return {**address, "width_m": cell["size_m"], "face_ids": face_ids, "point_m": point.tolist(),
                    "clipped_vertices_m": [patches[f] for f in face_ids]}
        offset = page["next_offset"]
    return None


def replay(client, step, entity_id=MOVER, part_id=MOVER):
    state = client.call("state_read", {"step": step})
    asset_ref = next(e["geometry_ref"] for e in state["world"]["entities"] if e["id"] == entity_id)
    def invoke(name, **kwargs):
        if name != "analyze_geometry_components":
            kwargs["step"] = step
        return client.call(name, kwargs)
    return inspect(invoke, asset_ref, entity_id, part_id)


def original_and_trials():
    path = MODEL_ROOT / SOURCE
    with closing(Session(read_json(EMPTY_WORLD))) as session:
        def invoke(name, **kwargs):
            return call(session, name, kwargs)
        asset_ref = invoke("import_model", source_path=SOURCE, part_ids=[MOVER], voxel_size_m=.2)["asset_ref"]
        invoke("instantiate_geometry_asset", base_version=0, asset_ref=asset_ref, entity_id="scene",
               translation_m=[0, 0, 0])
        original = inspect(invoke, asset_ref, "scene", MOVER)
    expected = {frozenset(region["face_ids"]) for region in original["regions"]}
    trials = []
    for seed, quarters in ((31, 0), (59, 1)):
        blob, key = prepare(path, MOVER, seed, yaw_quarters=quarters, translation=(.53, -.21, .17))
        with anonymous_session(blob, .2) as (asset, invoke):
            result = inspect(invoke, asset["asset_ref"], "scene", "surface")
        owners = key["face_owner"]
        restored = {frozenset(owners[f][1] for f in group["face_ids"]) for group in result["regions"]}
        if expected != restored:
            raise ValueError("appendage faces changed under anonymous remapping")
        trials.append({"seed": seed, "yaw_quarters": quarters, "asset_ref": asset["asset_ref"],
                       "regions_matched_exactly": len(restored)})
    return {**original, "anonymous_trials": trials}


if __name__ == "__main__":
    print(json.dumps(original_and_trials(), ensure_ascii=False, indent=2))
