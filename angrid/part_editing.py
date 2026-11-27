"""Detach or bisect a part while preserving its asset-local frame and source surface."""

import numpy as np
import trimesh

from .geometry_inspection import _part_occupied_bounds, _union_bounds
from .importers.gltf import voxelize_glb
from .mesh_export import encode_source_mesh, translated_scene_glb
from .mesh_partition import partition_mesh
from .plane_candidates import plane_face_candidates
from .source_mesh import load_source_part_mesh
from .volume import volume_counts
from .voxel_assets import _asset_digest, validate_voxel_asset
from .world import WorldError


def _rebuilt_asset(name, mesh, pitch, origin):
    # Share the original part's origin across the two files. Seam coordinates
    # then round identically while a distant part retains fine local detail.
    scene = trimesh.Scene(base_frame="__angrid_edit_root__")
    stored, transform, _ = encode_source_mesh(mesh, [0, 0, 0], origin)
    scene.add_geometry(stored, node_name=name, geom_name=name, transform=transform)
    blob = translated_scene_glb(scene, {name: transform[:3, 3].tolist()})
    asset = voxelize_glb(blob, pitch, preserve_origin=True)
    part, = asset["parts"]
    if part["part_id"] != name or not part["solid_topology"]["volume_classifiable"]:
        raise WorldError(f"{name}: encoded cut surface could not be certified as a solid")
    restored = load_source_part_mesh(blob, asset, part)
    # Read back every face and compare to its exact packed vertex and position.
    # This verifies the face IDs used by the receipt, including both new caps.
    expected = stored.triangles[:, :, [0, 2, 1]] * [1, -1, 1] + origin
    if not np.array_equal(restored.triangles, expected):
        raise WorldError(f"{name}: stored source faces differ from the encoded triangles")
    error = float(np.linalg.norm(restored.triangles - mesh.triangles, axis=2).max())
    triangles = restored.triangles - origin
    terms = np.einsum("ij,ij->i", triangles[:, 0], np.cross(triangles[:, 1], triangles[:, 2]))
    return (asset, blob, {name: error}), float(terms.sum() / 6)


def _subset(asset, parts):
    if not parts:
        return None
    if len(parts) == len(asset["parts"]):
        return asset, None, {}
    part_ids = [p["part_id"] for p in parts]
    result = {**asset, "parts": parts, "bounds_m": _union_bounds(p["bounds_m"] for p in parts),
              "voxel_bounds_m": _union_bounds(_part_occupied_bounds(p) for p in parts),
              "finest_cell_size_m": min(p["octree"].get("finest_cell_size_m", p["octree"]["cell_size_m"])
                                        for p in parts)}
    if asset.get("source", {}).get("format") == "angrid_native":
        result["recipe"] = {**asset["recipe"], "part_ids": part_ids}
    if "refinement_history" in result:
        result["refinement_history"] = [item for item in result["refinement_history"]
                                        if item["part_id"] in part_ids]
    if "import_report" in result:
        result["import_report"] = {"part_count": len(parts), "triangle_count": sum(p["triangle_count"] for p in parts),
                                   "voxel_count": sum(p["octree"]["occupied_cells"] for p in parts),
                                   **volume_counts(parts)}
    result["asset_ref"] = _asset_digest(result)
    return validate_voxel_asset(result), None, {}


def edit_part(asset, source, part_id, plane=None, keep_side="both"):
    """Return retained, detached, any untouched sibling parts, and the edit receipt."""
    if keep_side not in ("both", "negative", "positive") or (plane is None and keep_side != "both"):
        raise WorldError("keep_side selects both, positive or negative sides of a cutting plane")
    selected = next((p for p in asset["parts"] if p["part_id"] == part_id), None)
    if selected is None:
        raise WorldError(f"unknown part_id: {part_id}")
    others = [p for p in asset["parts"] if p is not selected]
    if plane is None:
        return _subset(asset, others), _subset(asset, [selected]), None, {"operation": "extract_part"}
    mesh = load_source_part_mesh(source, asset, selected)
    plane = tuple(v.tolist() if isinstance(v, np.ndarray) else v for v in plane)
    candidate_ids, search = plane_face_candidates(asset, selected, *plane)
    negative, positive, report = partition_mesh(mesh, *plane, candidate_face_ids=candidate_ids)
    report.update(search)
    if report.get("fallback_reason") == "excluded_faces_reached_plane":
        report["search_method"] = "direct"
    origin = .5 * mesh.bounds[0] + .5 * mesh.bounds[1]
    outputs = {}
    for side, piece in (("negative", negative), ("positive", positive)):
        if keep_side not in ("both", side):
            continue
        result, volume = _rebuilt_asset(part_id, piece, asset["voxel_size_m"], origin)
        outputs[side] = result
        report[side]["stored_volume_m3"] = volume
        report[side]["max_vertex_encoding_error_m"] = result[2][part_id]
    left, right = outputs.get("negative"), outputs.get("positive")
    if keep_side != "both":
        left, right = outputs[keep_side], None
        report["keep_side"] = keep_side
    return left, right, _subset(asset, others), {"operation": "split_part", **report}
