"""Reconstruct immutable part meshes in asset-local metres for geometry queries."""

from hashlib import sha256
from io import BytesIO
import json
import struct

from .native_shapes import native_part_mesh
from .voxel_assets import MAX_TRIANGLES
from ...core.errors import WorldError
from ...core.geometry_reads import current_geometry_reads


MAX_SOURCE_BYTES = 50 * 1024 * 1024
MAX_SURFACE_PAGE_SIZE = 256

GLTF_Y_UP_TO_Z_UP = (
    (1.0, 0.0, 0.0, 0.0),
    (0.0, 0.0, -1.0, 0.0),
    (0.0, 1.0, 0.0, 0.0),
    (0.0, 0.0, 0.0, 1.0),
)


def indexed_part_mesh(asset, part_id):
    """Rebuild a part from persisted faces, welding only exactly coincident vertices."""
    import numpy as np
    import trimesh

    triangles = asset.read_surface_faces(part_id)
    vertices, indices = np.unique(triangles.reshape(-1, 3), axis=0, return_inverse=True)
    return trimesh.Trimesh(vertices=vertices, faces=indices.reshape(-1, 3), process=False)


def prepare_importer_runtime():
    """Load native geometry dependencies before HTTP worker threads receive requests."""
    try:
        import numpy  # noqa: F401
        import scipy.ndimage  # noqa: F401
        import trimesh  # noqa: F401
    except ImportError as exc:
        raise WorldError(
            "GLB import requires trimesh, numpy, and scipy. Install project dependencies from requirements.txt"
        ) from exc


def validate_glb_header(source):
    """Check the GLB container and embedded-only contract before passing bytes to trimesh."""
    if len(source) < 20:
        raise WorldError("GLB has an incomplete header")
    magic, version, length, json_size, chunk = struct.unpack_from("<4sIII4s", source)
    if (magic, version, length, chunk) != (b"glTF", 2, len(source), b"JSON") or not 0 < json_size <= length - 20:
        raise WorldError("invalid glTF 2.0 binary container")
    try:
        header = json.loads(source[20:20 + json_size])
        if header["asset"]["version"] != "2.0":
            raise WorldError("expected glTF asset.version 2.0")
        if header.get("extensionsRequired"):
            raise WorldError("GLB with required extensions is unsupported by this importer")
        geometry_extensions = {
            "KHR_draco_mesh_compression", "EXT_meshopt_compression", "EXT_mesh_gpu_instancing",
            "KHR_mesh_quantization", "EXT_mesh_primitive_restart", "KHR_animation_pointer",
        }
        used_geometry_extensions = geometry_extensions.intersection(header.get("extensionsUsed", []))
        if used_geometry_extensions:
            raise WorldError(f"unsupported geometry extensions: {sorted(used_geometry_extensions)}")
        if header.get("animations"):
            raise WorldError("animated GLB scenes are unsupported; export the desired pose as static geometry")
        for section in ("buffers", "images"):
            for item in header.get(section, []):
                if "uri" in item and not str(item["uri"]).startswith("data:"):
                    raise WorldError("external GLB resources are unsupported; embed resources in the GLB")
        # Some accessors can omit a bufferView and allocate zero-filled arrays.
        # Bound their expanded scalar count, independent of the compressed file size.
        widths = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT2": 4, "MAT3": 9, "MAT4": 16}
        count = 0
        for entry in header["accessors"]:
            if type(entry["count"]) is not int or entry["count"] <= 0:
                raise WorldError("invalid GLB accessor count")
            count += entry["count"] * widths[entry["type"]]
        if count > MAX_SOURCE_BYTES // 2:
            raise WorldError("GLB exceeds the decoded accessor budget")
        if header.get("skins") or any("targets" in p for m in header["meshes"] for p in m["primitives"]):
            raise WorldError("skinned and morph-target meshes are unsupported; export a static mesh")
        if any(p.get("mode", 4) not in (4, 5) for m in header["meshes"] for p in m["primitives"]):
            raise WorldError("only triangle and triangle-strip GLB primitives are supported")
    except (KeyError, TypeError, AttributeError, RecursionError, UnicodeError, json.JSONDecodeError) as exc:
        raise WorldError("malformed glTF 2.0 JSON header") from exc


def load_source_part_mesh(source_bytes, asset, part):
    """Return the recorded source face order and the asset-local vertex coordinates."""
    return next(load_source_part_meshes(source_bytes, asset, [part]))


def normalized_part_mesh(scene, asset, part):
    """Reconstruct the same face order and binary64 asset-local vertices at import and recovery."""
    import numpy as np

    try:
        mesh = scene.geometry[part["source_mesh"]].copy()
        mesh.apply_transform(np.asarray(part["source_node_to_scene"], dtype=float).reshape((4, 4)))
        mesh.apply_transform(np.asarray(asset["source"]["source_to_asset"], dtype=float).reshape((4, 4)))
        mesh.merge_vertices(merge_tex=True, merge_norm=True)
        partition = part.get("component_source")
        if partition is not None:
            ids = partition["source_face_ids"]
            if ids[-1] >= len(mesh.faces):
                raise WorldError("component source face exceeds the archived mesh")
            mesh.update_faces(np.asarray(ids, dtype=np.int64))
            mesh.remove_unreferenced_vertices()
    except (KeyError, ValueError, TypeError, IndexError) as exc:
        raise WorldError(f"cannot reconstruct source triangles for {part['part_id']}: {exc}") from exc
    if len(mesh.faces) != part["triangle_count"]:
        raise WorldError(f"{part['part_id']}: source triangle ordering differs from the imported manifest")
    return mesh


def load_source_part_meshes(source_bytes, asset, parts):
    """Yield normalized meshes in selection order, parsing and verifying the GLB once."""
    if asset.get("source", {}).get("format") == "angrid_native":
        for part in parts:
            yield native_part_mesh(part)
        return
    prepare_importer_runtime()
    import trimesh

    expected_hash = asset.get("source", {}).get("sha256")
    if not isinstance(expected_hash, str) or sha256(source_bytes).hexdigest() != expected_hash:
        raise WorldError("source model bytes do not match the geometry asset")
    validate_glb_header(source_bytes)
    try:
        scene = trimesh.load_scene(BytesIO(source_bytes), file_type="glb", resolver={},
                                   merge_primitives=True, skip_materials=True, process=False)
    except (KeyError, ValueError, TypeError, IndexError) as exc:
        raise WorldError(f"cannot reconstruct source scene: {exc}") from exc
    reads = current_geometry_reads.get()
    if reads is not None:
        reads.source_scene_decodes += 1
        reads.source_scene_faces_decoded += sum(len(mesh.faces) for mesh in scene.geometry.values())
    for part in parts:
        mesh = normalized_part_mesh(scene, asset, part)
        # A consumer may resume this generator in a new query scope.
        reads = current_geometry_reads.get()
        if reads is not None:
            reads.source_part_mesh_loads += 1
            reads.source_mesh_faces_loaded += len(mesh.faces)
        yield mesh


def read_source_triangle_candidates(source_bytes, asset, part_id, face_ids, offset=0, limit=MAX_SURFACE_PAGE_SIZE):
    """Return referenced source faces in asset-local coordinates for one boundary leaf."""
    import numpy as np

    part = next((part for part in asset["parts"] if part["part_id"] == part_id), None)
    if part is None or part.get("surface_evidence") is None:
        raise WorldError(f"{part_id}: source triangle evidence is unavailable")
    if not isinstance(face_ids, list) or not 0 < len(face_ids) <= MAX_TRIANGLES:
        raise WorldError("triangle candidate references exceed their per-leaf budget")
    if type(offset) is not int or offset < 0:
        raise WorldError("surface_offset must be a non-negative integer")
    if type(limit) is not int or not 1 <= limit <= MAX_SURFACE_PAGE_SIZE:
        raise WorldError(f"surface_limit must be between 1 and {MAX_SURFACE_PAGE_SIZE}")
    if offset > len(face_ids):
        raise WorldError("surface_offset exceeds the candidate triangle count")
    if (any(type(face_id) is not int or not 0 <= face_id < part["triangle_count"] for face_id in face_ids)
            or face_ids != sorted(set(face_ids))):
        raise WorldError("invalid source triangle candidate references")
    mesh = load_source_part_mesh(source_bytes, asset, part)
    page_ids = face_ids[offset:offset + limit]
    triangles = mesh.triangles[np.asarray(page_ids, dtype=np.int64)]
    next_offset = offset + len(page_ids)
    coverage_status = (
        "conservative_candidate_cover"
        if part["surface_evidence"].get("candidate_coverage") == "conservative"
        else "unverified_candidate_subset"
    )
    return {
        "representation": part["surface_evidence"]["representation"],
        "method": part["surface_evidence"]["method"],
        "coverage_status": coverage_status,
        "coordinate_space": "asset_local",
        "surface_refs_count": len(face_ids),
        "offset": offset,
        "next_offset": next_offset if next_offset < len(face_ids) else None,
        "page_complete": next_offset >= len(face_ids),
        "face_ids": page_ids,
        "triangles_m": triangles.tolist(),
    }
