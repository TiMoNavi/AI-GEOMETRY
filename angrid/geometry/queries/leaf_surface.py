"""Read and compare exact source-mesh patches intersecting persisted octree leaves."""

from bisect import bisect_left
import math

from ...core.errors import WorldError
from ...core.rotation import rotate_vector
from ..assets.adaptive import IndexedAsset, octree_parts
from ..assets.source_mesh import MAX_SURFACE_PAGE_SIZE, load_source_part_mesh
from ..assets.voxel_assets import _cell_bounds, validate_voxel_asset
from ..spatial.surface_patches import clip_triangle_to_box


DEFAULT_PAGE_SIZE = 64


def read_leaf_surface_patches(
    asset,
    source_bytes,
    part_id,
    depth,
    morton,
    *,
    offset=0,
    limit=DEFAULT_PAGE_SIZE,
    face_id=None,
    surface_policy="source_mesh",
):
    """Return a candidate page exactly clipped to one stored boundary leaf.

    Pagination offsets address sorted candidate face IDs stored on the leaf.
    Each page scans at most the requested number of candidates, so it can
    contain fewer patches. candidate_count is the total stored ID count. A
    conservative candidate cover proves all intersections can be recovered
    across pages. Legacy or absent cover metadata only proves that returned
    patches came from the stored subset.
    """
    if not isinstance(asset, IndexedAsset):
        validate_voxel_asset(asset)
    if type(depth) is not int or type(morton) is not int:
        raise WorldError("leaf address must use integer depth and Morton values")
    if type(offset) is not int or offset < 0:
        raise WorldError("surface offset must be a non-negative integer")
    if type(limit) is not int or not 1 <= limit <= MAX_SURFACE_PAGE_SIZE:
        raise WorldError(f"surface limit must be between 1 and {MAX_SURFACE_PAGE_SIZE}")
    if surface_policy not in ("source_mesh", "indexed_only"):
        raise WorldError("unknown leaf surface_policy")
    if surface_policy == "indexed_only" and not isinstance(asset, IndexedAsset):
        raise WorldError("indexed leaf surfaces require a persisted face index")
    if surface_policy == "source_mesh" and not isinstance(source_bytes, (bytes, bytearray, memoryview)):
        raise WorldError("source_bytes must contain the original binary model")

    part = next((item for item in asset["parts"] if item["part_id"] == part_id), None)
    if part is None:
        raise WorldError(f"unknown geometry part_id: {part_id}")
    tree = part["octree"]
    if not 0 <= depth <= tree["max_depth"] or not 0 <= morton < (1 << (3 * depth)):
        raise WorldError("invalid leaf address")
    _, _, read_node = next(octree_parts(asset, part_id))
    node = read_node(depth, morton)
    if node is None or node.get("state") != "boundary":
        raise WorldError("the requested address must name a stored boundary leaf")
    face_ids = node.get("surface_refs")
    if not face_ids:
        raise WorldError("the requested boundary leaf has no source triangle candidates")
    if face_id is not None:
        if type(face_id) is not int or face_id < 0:
            raise WorldError("face_id must be a non-negative integer")
        offset = bisect_left(face_ids, face_id)
        if offset == len(face_ids) or face_ids[offset] != face_id:
            raise WorldError("face_id is not indexed in the requested boundary leaf")
        limit = 1
    if offset > len(face_ids):
        raise WorldError("surface offset exceeds the candidate triangle count")

    lower, upper = _cell_bounds(tree, depth, morton)
    page_ids = face_ids[offset:offset + limit]
    if surface_policy == "indexed_only":
        triangles = asset.read_surface_faces(part_id, page_ids)
    else:
        mesh = load_source_part_mesh(bytes(source_bytes), asset, part)
        triangles = mesh.vertices[mesh.faces[page_ids]]
    patches = []
    for face_id, triangle in zip(page_ids, triangles):
        patch = clip_triangle_to_box(triangle, lower, upper)
        if patch is not None:
            patches.append({"face_id": face_id, **patch})

    end = offset + len(page_ids)
    evidence = part.get("surface_evidence") or {}
    conservative = evidence.get("candidate_coverage") == "conservative"
    native = asset.get("source", {}).get("format") == "angrid_native"
    source = ({"asset_ref": asset["asset_ref"], "kind": "native_analytic_surface"} if native else
              {"sha256": asset["source"]["sha256"]})
    return {
        "representation": "clipped_native_triangle_patches" if native else "clipped_source_triangle_patches",
        "method": "exact_binary64_fraction_clip",
        "surface_policy": surface_policy,
        "coordinate_space": "asset_local",
        "address": {
            "part_id": part_id,
            "depth": depth,
            "morton": morton,
            "lower_m": list(lower),
            "upper_m": list(upper),
        },
        "source": {
            **source,
            **({"mesh": part["source_mesh"]} if surface_policy == "source_mesh" else {}),
            "face_index_space": evidence.get(
                "face_index_space", "normalized_part_triangle_order"
            ),
            "candidate_method": evidence.get("method", "legacy_unspecified"),
        },
        "evidence": {
            "candidate_coverage": "conservative" if conservative else "unverified_subset",
            "patch_coverage": (
                "complete_for_source_mesh" if conservative else "referenced_candidates_only"
            ),
            "intersection_test": "exact_for_binary64_input_coordinates",
        },
        "candidate_count": len(face_ids),
        "offset": offset,
        "scanned_count": len(page_ids),
        "returned_patch_count": len(patches),
        "next_offset": end if end < len(face_ids) else None,
        "page_complete": end >= len(face_ids),
        "patches": patches,
    }


def leaf_plane_witness(asset, source, address, axes, translation):
    """One area-bearing face clipped to a leaf, with its normal in the measurement frame."""
    page = read_leaf_surface_patches(asset, source, address["part_id"], address["depth"], address["morton"],
                                     face_id=address["face_id"])
    if not page["patches"] or page["patches"][0]["dimension"] != 2:
        raise WorldError("the requested face must intersect the leaf in a positive-area polygon")
    patch = page["patches"][0]
    normal = rotate_vector(axes, patch["normal"])
    length = math.hypot(*normal)
    return {**address, "asset_ref": asset["asset_ref"], "normal_world": [x / length for x in normal],
            "vertices_world_m": [[v + t for v, t in zip(rotate_vector(axes, p), translation)]
                                 for p in patch["vertices_m"]],
            "cell_size_m": page["address"]["upper_m"][0] - page["address"]["lower_m"][0],
            "patch_dimension": 2, "patch_coverage": page["evidence"]["patch_coverage"]}


def smaller_plane_angle_deg(a, b):
    """Unoriented dihedral angle in [0,90], including parallel and opposite normals."""
    cross = (a[1]*b[2] - a[2]*b[1], a[2]*b[0] - a[0]*b[2], a[0]*b[1] - a[1]*b[0])
    return math.degrees(math.atan2(math.hypot(*cross), abs(sum(x*y for x, y in zip(a, b)))))
