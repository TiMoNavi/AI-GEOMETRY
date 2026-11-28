"""Inspect and translate one edge-connected planar patch of a source triangle mesh."""

import math

import numpy as np
import trimesh

from .part_editing import _rebuilt_asset
from ..queries.plane_candidates import plane_face_candidates
from ..topology.solid_topology import SolidTopology
from ..assets.source_mesh import indexed_part_mesh, load_source_part_mesh
from ...core.errors import WorldError
from ...core.validation import finite_number


DEFAULT_PLANE_TOLERANCE_M = 1e-7
NORMAL_TOLERANCE_DEG = 1e-5


def _selection(asset, source, part_id, seed_face_id, plane_tolerance_m):
    part = next((part for part in asset["parts"] if part["part_id"] == part_id), None)
    if part is None:
        raise WorldError(f"unknown part_id: {part_id}")
    if type(seed_face_id) is not int or not 0 <= seed_face_id < part["triangle_count"]:
        raise WorldError("seed_face_id must address a source triangle in the selected part")
    if not finite_number(plane_tolerance_m) or plane_tolerance_m <= 0:
        raise WorldError("plane_tolerance_m must be finite and positive")

    mesh = indexed_part_mesh(asset, part_id) if source is None else load_source_part_mesh(source, asset, part)
    normal = mesh.face_normals[seed_face_id]
    if np.linalg.norm(normal) < .99:
        raise WorldError("seed triangle has no reliable normal")
    anchor = mesh.triangles[seed_face_id, 0]
    candidates, search = plane_face_candidates(asset, part, anchor.tolist(), normal.tolist(),
                                                tolerance_m=plane_tolerance_m)
    if candidates is None:
        candidates = np.arange(len(mesh.faces))
    candidates = np.asarray(candidates, dtype=int)
    distances = (mesh.triangles[candidates] - anchor) @ normal
    aligned = mesh.face_normals[candidates] @ normal >= math.cos(math.radians(NORMAL_TOLERANCE_DEG))
    eligible = np.zeros(len(mesh.faces), dtype=bool)
    eligible[candidates] = aligned & (np.max(np.abs(distances), axis=1) <= plane_tolerance_m)
    if not eligible[seed_face_id]:
        raise WorldError("seed triangle could not be verified on its plane")
    edges = mesh.face_adjacency
    labels = trimesh.graph.connected_component_labels(edges[eligible[edges].all(axis=1)], len(mesh.faces))
    selected = labels == labels[seed_face_id]
    ids = np.flatnonzero(selected)
    vertices = np.unique(mesh.faces[selected])
    adjacent = np.isin(mesh.faces, vertices).any(axis=1) & ~selected
    points = mesh.vertices[vertices]
    receipt = {
        **search, "asset_ref": asset["asset_ref"], "part_id": part_id, "coordinate_space": "asset_local",
        "seed_face_id": seed_face_id, "normal": normal.tolist(), "plane_point_m": anchor.tolist(),
        "plane_tolerance_m": plane_tolerance_m, "normal_tolerance_deg": NORMAL_TOLERANCE_DEG,
        "source_triangle_count": len(mesh.faces), "candidate_triangle_count": len(candidates),
        "selected_face_ids": ids[:128].tolist(), "selected_face_ids_truncated": len(ids) > 128,
        "selected_face_count": len(ids), "selected_vertex_count": len(vertices),
        "affected_adjacent_face_count": int(adjacent.sum()), "patch_area_m2": float(mesh.area_faces[selected].sum()),
        "bounds_m": {"min": points.min(axis=0).tolist(), "max": points.max(axis=0).tolist()},
    }
    return mesh, vertices, receipt


def inspect_planar_patch(asset, source, part_id, seed_face_id, plane_tolerance_m=DEFAULT_PLANE_TOLERANCE_M):
    report = _selection(asset, source, part_id, seed_face_id, plane_tolerance_m)[2]
    return {**report, "datum": {"kind": "plane", "point_m": report["plane_point_m"], "normal": report["normal"]}}


def offset_planar_patch(asset, source, part_id, seed_face_id, offset_m, plane_tolerance_m=DEFAULT_PLANE_TOLERANCE_M,
                        *, output_faces=None):
    if len(asset["parts"]) != 1:
        raise WorldError("offset requires a single-part instance. Import the intended part using part_ids "
                         "or extract it into its own instance before editing.")
    if not finite_number(offset_m) or offset_m == 0:
        raise WorldError("offset_m must be finite and nonzero")
    mesh, vertices, report = _selection(asset, source, part_id, seed_face_id, plane_tolerance_m)
    topology = SolidTopology.from_mesh(mesh)
    if not topology.volume_classifiable:
        raise WorldError(f"source part could not be certified as a solid: {topology.reason}")
    edited = mesh.copy()
    delta = np.asarray(report["normal"]) * offset_m
    edited.vertices[vertices] += delta
    if not np.isfinite(edited.vertices).all():
        raise WorldError("offset exceeds the supported coordinate range")
    if np.any(np.einsum("ij,ij->i", mesh.face_normals, edited.face_normals) <= 0):
        raise WorldError("offset would collapse or reverse incident triangles")

    origin = .5 * mesh.bounds[0] + .5 * mesh.bounds[1]
    output_faces = {} if output_faces is None else output_faces
    (after, blob, errors), _ = _rebuilt_asset(part_id, edited, asset["voxel_size_m"], origin,
                                             surface_faces=output_faces)
    # Compare the stored surface with the original, including rounding when
    # adding the offset in asset coordinates and when encoding the derived GLB.
    summary = after["parts"][0]["solid_topology"]
    structure = [(s.shell_id, s.orientation, s.parent_shell_id) for s in topology.shells]
    if summary["shells_truncated"]:
        actual = load_source_part_mesh(blob, after, after["parts"][0])
        stored_structure = [(s.shell_id, s.orientation, s.parent_shell_id) for s in SolidTopology.from_mesh(actual).shells]
    else:
        stored_structure = [(s["shell_id"], s["orientation"], s["parent_shell_id"]) for s in summary["shells"]]
    if stored_structure != structure:
        raise WorldError("edited shell orientation or nesting could not be preserved")
    changed_corners = np.isin(mesh.faces, vertices)
    displacement = output_faces[part_id] - mesh.triangles
    offset_error = float(np.linalg.norm(displacement[changed_corners] - delta, axis=1).max())
    fixed_error = float(np.linalg.norm(displacement[~changed_corners], axis=1).max(initial=0))
    if offset_error >= abs(offset_m) or max(fixed_error, offset_error) > plane_tolerance_m:
        raise WorldError("source encoding cannot represent this offset within the requested plane tolerance")
    return after, blob, {
        **report, "operation": "offset_planar_patch", "before_ref": asset["asset_ref"], "after_ref": after["asset_ref"],
        "offset_m": offset_m, "delta_m": delta.tolist(), "fixed_vertex_count": len(mesh.vertices) - len(vertices),
        "max_fixed_vertex_displacement_m": fixed_error, "max_offset_error_m": offset_error,
        "max_vertex_encoding_error_m": errors[part_id], "source_face_order_preserved": True,
        "surface_index_rebuild": "entire_edited_part", "before_bounds_m": asset["parts"][0]["bounds_m"],
        "after_bounds_m": after["parts"][0]["bounds_m"],
    }
