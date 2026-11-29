"""Detach or bisect a part while preserving its asset-local frame and source surface."""

import numpy as np
import trimesh

from ..queries.geometry_inspection import _part_occupied_bounds, _union_bounds
from ..io.glb_voxelization import voxelize_glb
from ..io.mesh_export import encode_source_mesh, translated_scene_glb
from .mesh_partition import partition_mesh
from ..queries.plane_candidates import plane_face_candidates
from ..assets.source_mesh import load_source_part_mesh
from ..assets.volume import volume_counts
from ..assets.voxel_assets import _asset_digest, validate_voxel_asset
from ...core.errors import WorldError


def _rebuilt_asset(name, mesh, pitch, origin, *, surface_faces=None):
    # Share the original part's origin across the two files. Seam coordinates
    # then round identically while a distant part retains fine local detail.
    scene = trimesh.Scene(base_frame="__angrid_edit_root__")
    stored, transform, _ = encode_source_mesh(mesh, [0, 0, 0], origin)
    scene.add_geometry(stored, node_name=name, geom_name=name, transform=transform)
    blob = translated_scene_glb(scene, {name: transform[:3, 3].tolist()})
    decoded_faces = {} if surface_faces is None else surface_faces
    asset = voxelize_glb(blob, pitch, preserve_origin=True, surface_faces=decoded_faces)
    part, = asset["parts"]
    if part["part_id"] != name or not part["solid_topology"]["volume_classifiable"]:
        raise WorldError(f"{name}: encoded cut surface could not be certified as a solid")
    restored = decoded_faces[name]
    # Read back every face and compare to its exact packed vertex and position.
    # This verifies the face IDs used by the receipt, including both new caps.
    expected = stored.triangles[:, :, [0, 2, 1]] * [1, -1, 1] + origin
    if not np.array_equal(restored, expected):
        raise WorldError(f"{name}: stored source faces differ from the encoded triangles")
    error = float(np.linalg.norm(restored - mesh.triangles, axis=2).max())
    triangles = restored - origin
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


def edit_part(asset, source, part_id, plane=None, keep_side="both", *, indexed_asset=None, output_indexes=None):
    """Return retained, detached, any untouched sibling parts, and the edit receipt."""
    if keep_side not in ("both", "negative", "positive") or (plane is None and keep_side != "both"):
        raise WorldError("keep_side selects both, positive or negative sides of a cutting plane")
    selected = next((p for p in asset["parts"] if p["part_id"] == part_id), None)
    if selected is None:
        raise WorldError(f"unknown part_id: {part_id}")
    others = [p for p in asset["parts"] if p is not selected]
    if plane is None:
        return _subset(asset, others), _subset(asset, [selected]), None, {"operation": "extract_part"}
    plane = tuple(v.tolist() if isinstance(v, np.ndarray) else v for v in plane)
    search_asset = asset if indexed_asset is None else indexed_asset
    search_part = next(p for p in search_asset["parts"] if p["part_id"] == part_id)
    candidate_ids, search = plane_face_candidates(search_asset, search_part, *plane, record_cut_cells=True)
    if indexed_asset is None:
        mesh = load_source_part_mesh(source, asset, selected)
    else:
        triangles = indexed_asset.read_surface_faces(part_id)
        vertices, faces = np.unique(triangles.reshape(-1, 3), axis=0, return_inverse=True)
        mesh = trimesh.Trimesh(vertices, faces.reshape(-1, 3), process=False)
    negative, positive, report = partition_mesh(mesh, *plane, candidate_face_ids=candidate_ids)
    report.update(search)
    if report.get("fallback_reason") == "excluded_faces_reached_plane":
        report["search_method"] = "direct"
    tree = selected["octree"]
    localization = {**search, "cut_method": report["search_method"],
                    "candidate_face_count": len(candidate_ids) if candidate_ids is not None else None,
                    "source_triangle_count": report["source_triangle_count"],
                    "plane_point_m": report["plane_point_m"], "plane_normal": report["plane_normal"],
                    "coordinate_space": "parent_asset_local", "tolerance_m": report["tolerance_m"]}
    if search["search_method"] == "octree":
        localization["tree"] = {k: tree[k] for k in ("origin_m", "root_size_m", "max_depth")}
    if "fallback_reason" in report:
        localization["fallback_reason"] = report["fallback_reason"]
    origin = .5 * mesh.bounds[0] + .5 * mesh.bounds[1]
    outputs = {}
    for side, piece in (("negative", negative), ("positive", positive)):
        if keep_side not in ("both", side):
            continue
        face_index = {}
        result, volume = _rebuilt_asset(part_id, piece, asset["voxel_size_m"], origin, surface_faces=face_index)
        after = result[0]
        face_ids = report[side]["source_face_ids"]
        parent = {"asset_ref": asset["asset_ref"], "part_id": part_id,
                  "face_index_space": (selected.get("surface_evidence") or {}).get(
                      "face_index_space", "normalized_part_triangle_order"), "source_face_ids": face_ids}
        lineage = {"version": 1, "operation": "plane_split", "side": side, "parent": parent,
                   "null_parent_face": "generated_planar_cap", "localization": localization}
        previous = selected.get("cut_provenance")
        if previous:
            ancestor = previous.get("first_traced_input", previous["parent"])
            prior_ids = ancestor["source_face_ids"]
            lineage["first_traced_input"] = {**ancestor, "source_face_ids": [
                prior_ids[f] if f is not None else None for f in face_ids]}
        after["parts"][0]["cut_provenance"] = lineage
        after["asset_ref"] = _asset_digest(after)
        if output_indexes is not None:
            output_indexes[after["asset_ref"]] = face_index
        outputs[side] = result
        report[side]["stored_volume_m3"] = volume
        report[side]["max_vertex_encoding_error_m"] = result[2][part_id]
    left, right = outputs.get("negative"), outputs.get("positive")
    if keep_side != "both":
        left, right = outputs[keep_side], None
        report["keep_side"] = keep_side
    return left, right, _subset(asset, others), {"operation": "split_part", **report}
