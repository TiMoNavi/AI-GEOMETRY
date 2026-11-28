"""Detach the three Q10 insertion pins and three tail fins, preserve their assembly, and replay docking."""

from base64 import b64decode
from collections import defaultdict
from contextlib import closing
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from time import perf_counter

import numpy as np
import trimesh

from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.errors import WorldError
from angrid.core.world import read_json
from angrid.geometry.assets.source_mesh import GLTF_Y_UP_TO_Z_UP, load_source_part_mesh
from angrid.geometry.editing.mesh_partition import _cap
from angrid.geometry.queries.surface_region_boundary import inspect_surface_region_boundary
from angrid.geometry.topology.boundary import boundary_edges
from angrid.importers import import_model
from experiments.assembly import contest_appendage_regions, contest_docking as docking
from experiments.observation.platform_recursive_document import SOURCE, call


ROOT = Path(__file__).resolve().parents[2]
OUTPUT_DIR = ROOT / "outputs" / "task10-recursive-refinement" / "rocket-parts"
PART_IDS = ("B001", "B002")
ROOT_ENTITY = "rocket-assembly"
COMPONENTS = (
    ("rocket-pin-1", "insertion_pin_1"),
    ("rocket-pin-2", "insertion_pin_2"),
    ("rocket-pin-3", "insertion_pin_3"),
    ("rocket-fin-1", "tail_fin_1"),
    ("rocket-fin-2", "tail_fin_2"),
    ("rocket-fin-3", "tail_fin_3"),
)


def indexed_mesh(triangles):
    vertices, inverse = np.unique(np.asarray(triangles).reshape(-1, 3), axis=0, return_inverse=True)
    faces = inverse.reshape(-1, 3)
    return vertices, faces, trimesh.Trimesh(vertices=vertices, faces=faces, process=False)


def connected_face_groups(faces, selected_ids):
    edge_faces = defaultdict(list)
    for face_id in selected_ids:
        a, b, c = faces[face_id]
        for start, end in ((a, b), (b, c), (c, a)):
            edge_faces[tuple(sorted((int(start), int(end))))].append(int(face_id))
    adjacency = defaultdict(set)
    for linked in edge_faces.values():
        for face_id in linked:
            adjacency[face_id].update(other for other in linked if other != face_id)

    pending = set(map(int, selected_ids))
    groups = []
    while pending:
        first = pending.pop()
        stack = [first]
        group = [first]
        while stack:
            for other in adjacency[stack.pop()]:
                if other in pending:
                    pending.remove(other)
                    stack.append(other)
                    group.append(other)
        groups.append(sorted(group))
    return groups


def insertion_pin_groups(mesh):
    vertices, faces, topology = indexed_mesh(mesh.triangles)
    levels = np.unique(vertices[:, 2])
    base_z = levels[0]
    interface_z = float(levels[np.flatnonzero(levels > base_z + 1e-7)[0]])
    plane_faces = np.all(np.abs(vertices[faces, 2] - interface_z) <= 1e-7, axis=1)
    below_interface = np.max(vertices[faces, 2], axis=1) <= interface_z + 1e-7
    selected = np.flatnonzero(below_interface & ~plane_faces).tolist()
    groups = connected_face_groups(faces, selected)
    groups.sort(key=lambda group: float(mesh.triangles[group, :, 0].mean()))
    evidence = []
    for index, group in enumerate(groups, start=1):
        boundary = inspect_surface_region_boundary(topology, group)
        if not boundary["complete"] or len(boundary["components"]) != 1:
            raise ValueError(f"pin {index} did not produce one complete boundary component")
        loops = boundary["components"][0]["boundary_loops"]
        if len(loops) != 1:
            raise ValueError(f"pin {index} needs one root loop")
        points = np.asarray(loops[0]["vertices_m"])
        centered = points - points.mean(axis=0)
        _, _, basis = np.linalg.svd(centered, full_matrices=False)
        residual = float(np.max(np.abs(centered @ basis[-1])))
        if residual > 1e-8 or not np.allclose(points[:, 2], interface_z, atol=1e-8, rtol=0):
            raise ValueError(f"pin {index} attachment boundary is not planar")
        evidence.append({"id": f"insertion_pin_{index}", "source_face_ids": group,
                         "root_loop_edges": len(loops[0]["edges"]),
                         "root_loop_max_plane_residual_m": residual,
                         "interface_z_asset_local_m": interface_z})
    if len(groups) != 3:
        raise ValueError(f"expected three separated insertion-pin candidates, found {len(groups)}")
    return groups, evidence


def inferred_cap(mesh, face_ids):
    boundary = inspect_surface_region_boundary(mesh, face_ids)
    if (not boundary["complete"] or len(boundary["components"]) != 1
            or len(boundary["components"][0]["boundary_loops"]) != 1):
        raise ValueError("tail-fin region does not have one certified root loop")
    loop = boundary["components"][0]["boundary_loops"][0]
    points = np.asarray(loop["vertices_m"])
    vertex_ids = np.asarray(loop["vertex_ids"])
    _, _, basis = np.linalg.svd(points - points.mean(axis=0), full_matrices=False)
    seam = {(index, (index + 1) % len(points)) for index in range(len(points))}
    for normal in (basis[-1], -basis[-1]):
        try:
            cap, _, _ = _cap(points, normal, seam)
            return vertex_ids[cap].tolist(), loop, boundary
        except WorldError as exc:
            if "oriented seam" not in str(exc):
                raise
    raise ValueError("could not orient the inferred tail-fin interface disk")


def current_part(session, entity_id, part_id):
    entity = next(item for item in session.world["entities"] if item["id"] == entity_id)
    asset = session._store.get_asset(entity["geometry_ref"])
    source = session._store.surface_bytes(asset)
    part = next(item for item in asset["parts"] if item["part_id"] == part_id)
    mesh = load_source_part_mesh(source, asset, part)
    return entity, asset, source, part, mesh


def remap_faces(side, previous_owners, label, role):
    cap_ids = set(side["cap_face_ids"])
    owners = []
    for output_face_id, source_face_id in enumerate(side["source_face_ids"]):
        if output_face_id in cap_ids:
            owners.append(("cap", label, role))
        elif source_face_id is None:
            raise ValueError("detachment receipt has an unlabelled generated face")
        else:
            owners.append(previous_owners[source_face_id])
    return owners


def export_meshes(session, entity_ids):
    result = call(session, "model-export-geometry", {
        "entity_ids": entity_ids, "surface": "source", "mode": "parts", "verify_mesh": True,
    })
    blob = b64decode(result["content_base64"], validate=True)
    scene = trimesh.load_scene(BytesIO(blob), file_type="glb", process=False)
    meshes = {}
    for entry in result["meshes"]:
        spans = entry["triangle_sources"]
        if len(spans) != 1:
            raise ValueError("each exported entity should map to one source mesh")
        transform, mesh_name = scene.graph[entry["name"]]
        mesh = scene.geometry[mesh_name].copy()
        mesh.apply_transform(GLTF_Y_UP_TO_Z_UP @ transform)
        meshes[spans[0]["entity_id"]] = mesh
    return result, blob, meshes


def _piece_volume(session, entity_id):
    entity, asset, _, part, _ = current_part(session, entity_id, entity_id)
    topology = part.get("solid_topology") or {}
    if topology.get("shell_count") != 1 or topology.get("shells", [{}])[0].get("orientation") != "outward":
        raise ValueError(f"{entity_id} is not a single outward shell")
    return topology["volume_m3"]


def _render(output_path, meshes, part_owners, motion_report):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from mpl_toolkits.mplot3d.art3d import Poly3DCollection

    colors = {"B001": "#7B8D97", "B002": "#CBD3D5",
              "rocket-pin-1": "#E77D55", "rocket-pin-2": "#D76649", "rocket-pin-3": "#B74A3D",
              "rocket-fin-1": "#6DA7A1", "rocket-fin-2": "#4C8C88", "rocket-fin-3": "#39716F"}
    labels = {"B001": "Rocket body", "B002": "Launch platform",
              "rocket-pin-1": "Insertion pin 1", "rocket-pin-2": "Insertion pin 2",
              "rocket-pin-3": "Insertion pin 3", "rocket-fin-1": "Tail fin 1",
              "rocket-fin-2": "Tail fin 2", "rocket-fin-3": "Tail fin 3"}
    fig = plt.figure(figsize=(14, 7))
    fig.subplots_adjust(left=.035, right=.98, bottom=.16, top=.88, wspace=.1)
    views = [fig.add_subplot(1, 2, index, projection="3d") for index in (1, 2)]
    body_center = meshes["B001"].bounds.mean(axis=0)
    exploded = {}
    for entity_id in part_owners:
        if entity_id == "B001":
            exploded[entity_id] = np.zeros(3)
            continue
        center = meshes[entity_id].bounds.mean(axis=0)
        direction = center - body_center
        if np.linalg.norm(direction[:2]) > 1e-9:
            direction[:2] /= np.linalg.norm(direction[:2])
        direction[2] = 0.0
        distance = .82 if "pin" in entity_id else .88
        offset = direction * distance
        if "pin" in entity_id:
            offset[2] = -.48
        exploded[entity_id] = offset

    all_bounds = []
    for ax, is_exploded in zip(views, (False, True)):
        for entity_id, mesh in meshes.items():
            if entity_id not in colors or (is_exploded and entity_id == "B002"):
                continue
            shift = exploded.get(entity_id, np.zeros(3)) if is_exploded else np.zeros(3)
            triangles = mesh.triangles + shift
            ax.add_collection3d(Poly3DCollection(triangles, facecolors=colors[entity_id],
                                                 edgecolors="#33434A", linewidths=.08, alpha=.94))
            all_bounds.append(np.vstack((triangles.reshape(-1, 3).min(axis=0),
                                         triangles.reshape(-1, 3).max(axis=0))))
        ax.view_init(elev=22, azim=-58)
        ax.set_box_aspect((1, 1, 2.2))
        ax.set_xlabel("X (m)")
        ax.set_ylabel("Y (m)")
        ax.set_zlabel("Z (m)")
        ax.set_title("Q10 docking, components assembled" if not is_exploded
                     else "Rocket components separated for inspection", fontsize=12)

    bounds = np.asarray(all_bounds)
    lower, upper = bounds[:, 0].min(axis=0), bounds[:, 1].max(axis=0)
    center = (lower + upper) / 2
    radius = (upper - lower) / 2
    for ax in views:
        ax.set_xlim(center[0] - radius[0], center[0] + radius[0])
        ax.set_ylim(center[1] - radius[1], center[1] + radius[1])
        ax.set_zlim(center[2] - radius[2], center[2] + radius[2])
    legend_handles = [plt.Line2D([0], [0], marker="s", linestyle="", markersize=9,
                                 markerfacecolor=colors[entity_id], markeredgecolor="none", label=labels[entity_id])
                      for entity_id in ("B001", "rocket-pin-1", "rocket-pin-2", "rocket-pin-3",
                                        "rocket-fin-1", "rocket-fin-2", "rocket-fin-3", "B002")]
    fig.legend(handles=legend_handles, loc="lower center", bbox_to_anchor=(.5, .015),
               ncol=4, frameon=False)
    fig.suptitle("Task 10 preserved rocket hierarchy and insertion interfaces", fontsize=16, weight="bold")
    fig.savefig(output_path, dpi=170, bbox_inches="tight")
    plt.close(fig)


def run(output_dir=OUTPUT_DIR):
    output_dir.mkdir(parents=True, exist_ok=True)
    input_path = docking.MODEL_ROOT / SOURCE
    source = input_path.read_bytes()
    started = perf_counter()
    asset, _ = import_model(SOURCE, voxel_size_m=.2, part_ids=list(PART_IDS))
    original_asset = asset
    original_part = next(part for part in asset["parts"] if part["part_id"] == docking.MOVER)
    original_mesh = load_source_part_mesh(source, asset, original_part)
    pin_groups, pin_evidence = insertion_pin_groups(original_mesh)

    with closing(Session(read_json(EMPTY_WORLD))) as session:
        imported = call(session, "import_model", {
            "source_path": SOURCE, "part_ids": list(PART_IDS), "voxel_size_m": .2,
        })
        if imported["asset_ref"] != original_asset["asset_ref"]:
            raise ValueError("offline and Session imports do not identify the same immutable asset")
        shift = [-imported["source"]["source_to_asset"][index] for index in (3, 7, 11)]
        call(session, "instantiate_geometry_asset", {
            "base_version": session.world["version"], "entity_id": docking.MOVER,
            "asset_ref": imported["asset_ref"], "translation_m": shift,
        })
        call(session, "geometry-extract-part", {
            "base_version": session.world["version"], "entity_id": docking.MOVER,
            "part_id": docking.FIXTURE, "new_entity_id": docking.FIXTURE,
        })
        posed_glb, docking_report = docking.solve(session, source, (shift, imported["asset_ref"]))

        def inspect_tool(name, **kwargs):
            return call(session, name, kwargs)

        fins = contest_appendage_regions.inspect(inspect_tool, imported["asset_ref"],
                                                 docking.MOVER, docking.MOVER)
        if len(fins["regions"]) != 3:
            raise ValueError("the cylindrical-shell survey did not identify exactly three tail fins")
        fin_groups = [region["face_ids"] for region in fins["regions"]]
        for pin_group in pin_groups:
            if any(set(pin_group).intersection(fin_group) for fin_group in fin_groups):
                raise ValueError("pin and fin candidate face ownership overlaps")

        original_world = docking.scene_meshes(source)
        _, _, _, _, input_mesh = current_part(session, docking.MOVER, docking.MOVER)
        _, _, indexed_input = indexed_mesh(input_mesh.triangles)
        owner_map = [("source", face_id) for face_id in range(len(input_mesh.faces))]
        children = {}
        receipts = []
        all_regions = [
            (name, entity_id, group, False)
            for (entity_id, name), group in zip(COMPONENTS[:3], pin_groups, strict=True)
        ] + [
            (name, entity_id, group, True)
            for (entity_id, name), group in zip(COMPONENTS[3:], fin_groups, strict=True)
        ]
        for name, entity_id, original_face_ids, inferred in all_regions:
            selected = set(original_face_ids)
            current_face_ids = [index for index, owner in enumerate(owner_map)
                                if owner[0] == "source" and owner[1] in selected]
            if len(current_face_ids) != len(original_face_ids):
                raise ValueError(f"could not remap all source faces for {name}")
            entity, current_asset, _, _, current_mesh = current_part(session, docking.MOVER, docking.MOVER)
            _, _, current_topology = indexed_mesh(current_mesh.triangles)
            args = {"base_version": session.world["version"], "entity_id": docking.MOVER,
                    "part_id": docking.MOVER, "asset_ref": entity["geometry_ref"],
                    "new_entity_id": entity_id, "face_ids": current_face_ids}
            loop = None
            if inferred:
                cap, loop, _ = inferred_cap(current_mesh, current_face_ids)
                args["interface_triangles"] = cap
            call(session, "geometry-detach-surface-region", args,
                 f"在独立副本中按已验证的闭合根环拆出{name}，保留原父级位姿。")
            state = call(session, "state_read", {"step": session.head})
            edit = state["entry"]["geometry_edit"]
            retained_owners = remap_faces(edit["retained"], owner_map, name, "body")
            child_owners = remap_faces(edit["detached"], owner_map, name, "child")
            children[entity_id] = {"label": name, "owners": child_owners,
                                   "face_ids": list(original_face_ids),
                                   "interface_inferred": inferred,
                                   "root_loop_edges": (len(loop["edges"]) if loop else
                                                       pin_evidence[len(receipts)]["root_loop_edges"]),
                                   "root_loop_max_plane_residual_m": (
                                       float(np.max(np.abs((np.asarray(loop["vertices_m"])
                                           - np.mean(loop["vertices_m"], axis=0))
                                           @ np.linalg.svd(np.asarray(loop["vertices_m"])
                                               - np.mean(loop["vertices_m"], axis=0),
                                               full_matrices=False)[2][-1]))) if loop else 0.0),
                                   "interface_basis": edit["interface_basis"],
                                   "volume_m3": edit["detached"]["stored_volume_m3"]}
            owner_map = retained_owners
            receipts.append({"entity_id": entity_id, "label": name,
                             "face_count": len(original_face_ids),
                             "interface_basis": edit["interface_basis"],
                             "root_loop_edges": children[entity_id]["root_loop_edges"],
                             "root_loop_max_plane_residual_m": children[entity_id]["root_loop_max_plane_residual_m"],
                             "source_volume_m3": edit["source_volume_m3"],
                             "retained_volume_m3": edit["retained"]["stored_volume_m3"],
                             "detached_volume_m3": edit["detached"]["stored_volume_m3"],
                             "volume_residual_m3": edit["volume_residual_m3"],
                             "volume_tolerance_m3": 4 * current_mesh.area * max(
                                 edit["retained"]["max_vertex_encoding_error_m"],
                                 edit["detached"]["max_vertex_encoding_error_m"]),
                             "partition_certificate": edit["partition_certificate"]})

        call(session, "geometry-create-assembly", {
            "base_version": session.world["version"], "entity_id": ROOT_ENTITY, "translation_m": [0, 0, 0],
        })
        physical_entities = [docking.MOVER, *(entity_id for entity_id, _ in COMPONENTS)]
        initial_bounds = {}
        for entity_id in physical_entities:
            initial_bounds[entity_id] = call(session, "query_entity_bounds", {"entity_id": entity_id})[
                "source_geometry_bounds_world_m"]
            call(session, "geometry-reparent-entity", {
                "base_version": session.world["version"], "entity_id": entity_id,
                "parent_id": ROOT_ENTITY, "keep_world": True,
            })
        children_receipt = call(session, "geometry-list-children", {"entity_id": ROOT_ENTITY})
        actual_children = sorted(row["id"] for row in children_receipt["children"])
        if actual_children != sorted(physical_entities):
            raise ValueError("rocket assembly does not contain the expected seven solid children")
        for entity_id in physical_entities:
            after = call(session, "query_entity_bounds", {"entity_id": entity_id})["source_geometry_bounds_world_m"]
            if any(not np.allclose(after[key], initial_bounds[entity_id][key], atol=1e-10, rtol=0)
                   for key in ("min", "max")):
                raise ValueError(f"parenting changed the world-space pose of {entity_id}")

        fit, = docking_report["registration"]["candidates"]
        call(session, "geometry-rotate", {
            "base_version": session.world["version"], "ids": [ROOT_ENTITY], "pivot_m": [
                *fit["pivot_xy_m"], docking_report["support_initial_z_m"]],
            "axis": "z", "angle_deg": fit["rotation_deg"],
        })
        call(session, "translate", {"base_version": session.world["version"], "ids": [ROOT_ENTITY],
                                     "unit": "m", "delta": [*fit["pivot_delta_xy_m"], 0]})
        dz = docking_report["displacement_z_m"]
        component_sweeps = {}
        for entity_id in physical_entities:
            component_sweeps[entity_id] = call(session, "motion-check-translation", {
                "moving_entity_id": entity_id, "fixed_entity_id": docking.FIXTURE,
                "displacement_m": [0, 0, dz], "surface_policy": "indexed_only",
                "max_cells": 1000000, "triangle_budget": 1000000,
            })
        sweep = component_sweeps[docking.MOVER]
        support = sweep.get("support_witness") or {}
        if any(not result["complete"] or result["penetration"] is not False
               for result in component_sweeps.values()):
            raise ValueError("at least one rigid child has an incomplete or penetrating descent path")
        if (not sweep["end_support_contact"] or sweep["first_boundary_contact_t_exact"] != "1"
                or support.get("moving_face_id") not in docking_report["bearing_source_face_ids"]
                or support.get("fixed_face_id") not in docking_report["platform_top_face_ids"]):
            raise ValueError("the rocket-body support contact failed the complete Q10 descent check")
        call(session, "translate", {"base_version": session.world["version"], "ids": [ROOT_ENTITY],
                                     "unit": "m", "delta": [0, 0, dz]})

        entity_ids = [*physical_entities, docking.FIXTURE]
        export, blob, exported_meshes = export_meshes(session, entity_ids)
        output_path = output_dir / "rocket-seven-parts-docked.glb"
        output_path.write_bytes(blob)
        original_faces = len(original_world[docking.MOVER].faces)
        expected = trimesh.transform_points(original_world[docking.MOVER].triangles.reshape(-1, 3),
                                            np.asarray(docking_report["final_world_transform"])).reshape(-1, 3, 3)
        owner_sources = []
        exterior_error = 0.0
        cap_triangles = defaultdict(dict)
        closed_checks = {}
        part_owners = {docking.MOVER: owner_map, **{entity_id: row["owners"] for entity_id, row in children.items()}}
        for entity_id, owners in part_owners.items():
            mesh = exported_meshes[entity_id]
            if len(mesh.triangles) != len(owners):
                raise ValueError(f"export triangle count does not match face lineage for {entity_id}")
            watertight = mesh.copy()
            watertight.merge_vertices()
            closed_checks[entity_id] = {"watertight": bool(watertight.is_watertight),
                                        "winding_consistent": bool(watertight.is_winding_consistent),
                                        "outward_solid": bool(watertight.is_volume)}
            if not watertight.is_volume:
                raise ValueError(f"exported child {entity_id} is not an outward closed solid")
            for face_id, owner in enumerate(owners):
                if owner[0] == "source":
                    owner_sources.append(owner[1])
                    error = float(np.max(np.abs(mesh.triangles[face_id] - expected[owner[1]])))
                    exterior_error = max(exterior_error, error)
                else:
                    cap_triangles[owner[1]].setdefault(owner[2], []).append(mesh.triangles[face_id])
        if sorted(owner_sources) != list(range(original_faces)):
            raise ValueError("the seven children do not own every original exterior face exactly once")
        if exterior_error > .001:
            raise ValueError(f"source exterior changed by {exterior_error:.6g} m after assembly motion")
        cap_error = 0.0
        for label, sides in cap_triangles.items():
            if set(sides) != {"body", "child"}:
                raise ValueError(f"the shared interface for {label} is missing one side")
            retained = np.asarray(sides["body"])
            detached = np.asarray(sides["child"])
            if retained.shape != detached.shape:
                raise ValueError(f"the paired interfaces for {label} have different triangle counts")
            cap_error = max(cap_error, float(np.max(np.abs(retained - detached[:, ::-1]))))
        if set(cap_triangles) != {row["label"] for row in children.values()} or cap_error > .001:
            raise ValueError("complementary inferred or planar interface disks did not survive export")

        fixed_error = float(np.max(np.abs(exported_meshes[docking.FIXTURE].triangles
                                         - original_world[docking.FIXTURE].triangles)))
        if fixed_error > .001:
            raise ValueError("platform changed while moving the segmented rocket assembly")
        volumes = {entity_id: children[entity_id]["volume_m3"] for entity_id, _ in COMPONENTS}
        volumes[docking.MOVER] = receipts[-1]["retained_volume_m3"]
        original_volume = receipts[0]["source_volume_m3"]
        volume_residual = sum(volumes.values()) - original_volume
        volume_tolerance = sum(row["volume_tolerance_m3"] for row in receipts)
        if abs(volume_residual) > volume_tolerance:
            raise ValueError(f"split pieces do not conserve rocket volume within encoding error: "
                             f"residual={volume_residual}, tolerance={volume_tolerance}")
        total_time = perf_counter() - started
        report = {
            "verdict": "pass", "experiment": "Q10 seven-solid decomposition and parent assembly replay",
            "source": SOURCE, "source_sha256": sha256(source).hexdigest(),
            "voxel_size_m": .2, "source_triangles": original_faces,
            "decomposition": {"root_entity": ROOT_ENTITY, "solid_child_entities": physical_entities,
                              "face_ownership_count": len(owner_sources),
                              "unique_source_face_owners": len(set(owner_sources)),
                              "missing_or_duplicate_source_faces": 0,
                              "components": [{"entity_id": docking.MOVER, "label": "rocket_body",
                                              "source_face_count": sum(owner[0] == "source" for owner in owner_map),
                                              "generated_cap_count": sum(owner[0] == "cap" for owner in owner_map),
                                              "volume_m3": volumes[docking.MOVER]},
                                             *[{"entity_id": entity_id, **children[entity_id],
                                                "volume_m3": volumes[entity_id]}
                                               for entity_id, _ in COMPONENTS]],
                              "sequential_detachments": receipts,
                              "closure": closed_checks,
                              "volume_residual_m3": volume_residual,
                              "volume_tolerance_m3": volume_tolerance,
                              "max_exported_exterior_vertex_error_m": exterior_error,
                              "max_shared_interface_coordinate_error_m": cap_error,
                              "platform_max_vertex_error_m": fixed_error},
            "assembly": {"parent": ROOT_ENTITY, "children": actual_children,
                         "world_pose_preserved_on_reparent": True,
                         "root_transform_m": docking_report["final_world_transform"]},
            "task10": {"registration": docking_report["registration"],
                       "motion_basis_by_child": {entity_id: result["geometry_basis"]
                                                 for entity_id, result in component_sweeps.items()},
                       "all_child_sweeps_complete": all(result["complete"] for result in component_sweeps.values()),
                       "penetration_by_child": {entity_id: result["penetration"]
                                                for entity_id, result in component_sweeps.items()},
                       "motion_complete": sweep["complete"], "penetration": sweep["penetration"],
                       "end_support_contact": sweep["end_support_contact"],
                       "first_boundary_contact_t_exact": sweep["first_boundary_contact_t_exact"],
                       "support_witness": support,
                       "inserted_pairs": docking_report["pairs"],
                       "all_children_moved_as_parent": True,
                       "descent_validation_scope": "All seven solid children were swept individually against B002 along the common parent displacement. Each complete result reported no penetration. B001 supplied the end support witness at t=1."},
            "elapsed_s": total_time, "export": str(output_path),
            "screenshot": str(output_dir / "rocket-seven-parts-docked.png"),
        }
        _render(output_dir / "rocket-seven-parts-docked.png", exported_meshes, part_owners, report["task10"])
        report_path = output_dir / "rocket-seven-parts-report.json"
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"verdict": report["verdict"], "solid_children": len(actual_children),
                          "source_faces_owned_once": report["decomposition"]["unique_source_face_owners"],
                          "source_face_count": original_faces, "volume_residual_m3": volume_residual,
                          "max_exterior_error_m": exterior_error, "max_interface_error_m": cap_error,
                          "motion_complete": sweep["complete"], "penetration": sweep["penetration"],
                          "elapsed_s": total_time, "report": str(report_path),
                          "screenshot": report["screenshot"]}, ensure_ascii=False, indent=2))
        return report


if __name__ == "__main__":
    run()









\r\n