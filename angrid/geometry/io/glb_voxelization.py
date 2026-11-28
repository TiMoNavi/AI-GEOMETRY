"""Build indexed voxel assets from GLB bytes supplied by importers or geometry edits."""

from hashlib import sha256
from io import BytesIO
import math
import re

from ...core.errors import WorldError
from ...core.validation import finite_number
from ..assets.source_mesh import GLTF_Y_UP_TO_Z_UP, MAX_SOURCE_BYTES, prepare_importer_runtime, validate_glb_header
from ..assets.volume import volume_counts
from ..assets.voxel_assets import (
    MAX_PART_GRID_CELLS, MAX_SURFACE_REFS_PER_ASSET, MAX_TOTAL_VOXELS, MAX_TRIANGLES,
    _CellSet, _asset_digest, _decode_morton, _make_octree, validate_voxel_asset,
)


MAX_SUBDIVIDED_TRIANGLES = 2_000_000
SURFACE_REF_CHUNK_SIZE = 65_536


def _part_id(name, used):
    normalized = re.sub(r"[^A-Za-z0-9_.-]+", "_", name).strip("_.-") or "part"
    candidate = normalized
    suffix = 2
    while candidate in used:
        candidate = f"{normalized}-{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate


def _surface_face_refs(mesh, pitch, max_iter, surface, part_id):
    """Build a conservative source-face cover for boundary cells.

    Subdivided triangles have a maximum edge shorter than half a voxel. Assigning
    each subtriangle's AABB to every overlapped voxel is conservative for surface
    coverage, while avoiding the large false-positive sets from whole-face AABBs.
    """
    import numpy as np
    import trimesh

    vertices, faces, source_faces = trimesh.remesh.subdivide_to_size(
        mesh.vertices, mesh.faces, max_edge=pitch / 2, max_iter=max_iter, return_index=True
    )
    centers_origin = np.asarray(surface.transform[:3, 3], dtype=np.float64)
    subtriangles = vertices[faces]
    lower = (subtriangles.min(axis=1) - centers_origin) / pitch - 0.5
    upper = (subtriangles.max(axis=1) - centers_origin) / pitch + 0.5
    coordinate_scale = max(1.0, float(np.max(np.abs(vertices / pitch))),
                          float(np.max(np.abs(centers_origin / pitch))))
    rounding_guard = 16 * np.finfo(float).eps * coordinate_scale
    first_cells = np.ceil(np.nextafter(lower - rounding_guard, -np.inf)).astype(np.int64)
    last_cells = np.floor(np.nextafter(upper + rounding_guard, np.inf)).astype(np.int64)
    refs = {}
    total_refs = 0

    for start in range(0, len(faces), SURFACE_REF_CHUNK_SIZE):
        stop = min(start + SURFACE_REF_CHUNK_SIZE, len(faces))
        source_batch = source_faces[start:stop].astype(np.int64, copy=False)
        for offset, face_id in enumerate(source_batch):
            subtriangle_index = start + offset
            ranges = zip(first_cells[subtriangle_index], last_cells[subtriangle_index])
            axes = [range(int(first), int(last) + 1) for first, last in ranges]
            for x in axes[0]:
                for y in axes[1]:
                    for z in axes[2]:
                        cell = (x, y, z)
                        cell_refs = refs.setdefault(cell, set())
                        if int(face_id) in cell_refs:
                            continue
                        cell_refs.add(int(face_id))
                        total_refs += 1
                        if total_refs > MAX_SURFACE_REFS_PER_ASSET:
                            raise WorldError(
                                f"{part_id}: source triangle references exceed the "
                                f"{MAX_SURFACE_REFS_PER_ASSET}-reference limit"
                            )
    return refs, set(refs)


def _classify_clear_regions(boundary, centers_origin, pitch, topology, part_id, remaining_voxels):
    """Classify each face-connected component of cells disjoint from all source faces."""
    import numpy as np
    from scipy.ndimage import label

    indices = np.asarray(list(boundary), dtype=np.int64)
    first = indices.min(axis=0)
    shape = tuple(indices.max(axis=0) - first + 1)
    if math.prod(map(int, shape)) > MAX_PART_GRID_CELLS:
        raise WorldError(f"{part_id}: voxel grid exceeds the {MAX_PART_GRID_CELLS}-cell limit")
    clear = np.ones(shape, dtype=bool)
    clear[tuple((indices - first).T)] = False
    regions, count = label(clear)  # Default 3-D connectivity uses the six shared faces.
    if not count:
        return boundary, True

    # Adjacent clear cell centres are joined by a surface-free segment. One
    # sample certifies that entire component, including enclosed pockets of air.
    starts = np.full(count + 1, regions.size, dtype=np.intp)
    np.minimum.at(starts, regions.ravel(), np.arange(regions.size))
    material = np.zeros(count + 1, dtype=bool)
    for region_id, linear_index in enumerate(starts[1:], start=1):
        sample = first + np.unravel_index(linear_index, shape)
        classification = topology.classify_clear_point(centers_origin + sample * pitch)
        if classification == "unknown":
            return boundary, False
        material[region_id] = classification == "solid"
    solid = material[regions]
    if len(boundary) + np.count_nonzero(solid) > remaining_voxels:
        raise WorldError(f"{part_id}: occupied voxel count exceeds the voxel budget")
    occupied = boundary.union(tuple(map(int, row)) for row in np.argwhere(solid) + first)
    return occupied, True


def _voxelization_budget(mesh, pitch, part_id):
    """Check the grid and subdivision limits before allocating or classifying any cells."""
    import numpy as np

    if not np.isfinite(mesh.vertices).all() or np.max(np.abs(mesh.vertices)) / pitch >= 2**51:
        raise WorldError(f"{part_id}: vertex coordinates exceed the supported voxel precision")
    triangles = mesh.triangles
    lengths = np.max([np.linalg.norm(triangles[:, i] - triangles[:, (i + 1) % 3], axis=1)
                      for i in range(3)], axis=0)
    if not np.isfinite(lengths).all() or len(lengths) > MAX_SUBDIVIDED_TRIANGLES:
        raise WorldError(f"{part_id}: mesh exceeds supported subdivision limits")
    extents = mesh.extents
    candidate = pitch
    reason = None
    while True:
        if math.prod(math.ceil(float(length) / candidate) + 2 for length in extents) > MAX_PART_GRID_CELLS:
            failure = f"voxel grid exceeds the {MAX_PART_GRID_CELLS}-cell limit"
        else:
            levels = np.ceil(np.log2(np.maximum(1, lengths / candidate * 2)))
            if np.sum(4.0 ** levels) <= MAX_SUBDIVIDED_TRIANGLES:
                return reason, candidate, int(levels.max())
            failure = "surface subdivision exceeds the triangle budget"
        reason = reason or failure
        candidate *= 2


def _voxelize_mesh(mesh, pitch, part_id, remaining_voxels, *, topology, max_iter):
    try:
        surface = mesh.voxelized(pitch, max_iter=max_iter)
        boundary_indices = surface.sparse_indices
        if not len(boundary_indices) or len(boundary_indices) > remaining_voxels:
            raise WorldError(f"{part_id}: surface voxel count is empty or exceeds the voxel budget")
        closed = bool(mesh.is_watertight and topology.volume_classifiable)
        boundary = {tuple(map(int, row)) for row in boundary_indices}
        face_refs, certified_boundary_candidates = _surface_face_refs(
            mesh, pitch, max_iter, surface, part_id
        )
        boundary.update(certified_boundary_candidates)
        if len(boundary) > remaining_voxels:
            raise WorldError(f"{part_id}: boundary voxel count exceeds the voxel budget")
        if closed:
            occupied, closed = _classify_clear_regions(
                boundary, surface.transform[:3, 3], pitch, topology, part_id, remaining_voxels
            )
        else:
            occupied = boundary
        indices = _CellSet(occupied, boundary, face_refs)
        grid_origin = surface.transform[:3, 3] - pitch / 2
        return _make_octree(indices, pitch, grid_origin, closed=closed), bool(mesh.is_watertight), closed
    except WorldError:
        raise
    except Exception as exc:
        raise WorldError(f"{part_id}: GLB mesh voxelization failed: {exc}") from exc


def voxelize_glb(raw_source, voxel_size_m, part_ids=None, *, source_uri=None, preserve_origin=False,
                 surface_faces=None, projection_grids=None, refinement_meshes=None):
    """Build the same indexed asset from imported bytes or a newly cut surface."""
    prepare_importer_runtime()
    if not finite_number(voxel_size_m) or voxel_size_m <= 0:
        raise WorldError("voxel_size_m must be a finite positive length in metres")
    if part_ids is None:
        part_ids = []
    if not isinstance(part_ids, (list, tuple)) or (
        part_ids and (not all(isinstance(value, str) and value for value in part_ids)
                      or len(part_ids) != len(set(part_ids)))
    ):
        raise WorldError("part_ids must be a list of distinct non-empty glTF node names")
    if len(raw_source) > MAX_SOURCE_BYTES:
        raise WorldError(f"GLB exceeds the {MAX_SOURCE_BYTES} byte import limit")
    validate_glb_header(raw_source)
    source_hash = sha256(raw_source).hexdigest()
    import trimesh
    import numpy as np
    try:
        scene = trimesh.load_scene(BytesIO(raw_source), file_type="glb", resolver={},
                                   merge_primitives=True, skip_materials=True, process=False)
    except Exception as exc:
        raise WorldError(f"cannot parse glTF 2.0 binary scene: {exc}") from exc
    if not isinstance(scene, trimesh.Scene) or not scene.graph.nodes_geometry:
        raise WorldError("GLB contains no mesh nodes")
    from ...core.geometry_reads import current_geometry_reads
    import_reads = current_geometry_reads.get() if source_uri is not None else None
    if import_reads is not None:
        import_reads.source_scene_decodes += 1
        import_reads.source_scene_faces_decoded += sum(len(item.faces) for item in scene.geometry.values())
    selected_nodes = set(part_ids)
    available_nodes = set(scene.graph.nodes_geometry)
    if selected_nodes - available_nodes:
        raise WorldError(f"unknown glTF node names: {sorted(selected_nodes - available_nodes)}")
    nodes = sorted(available_nodes if not selected_nodes else selected_nodes)
    from .projected_grid import build_projection_grid, projection_specs
    requested_grids = projection_specs(projection_grids, nodes)
    parts = []
    all_minimum = [math.inf, math.inf, math.inf]
    all_maximum = [-math.inf, -math.inf, -math.inf]
    used_ids = set()
    triangle_count = 0
    voxel_count = 0
    rotation = np.asarray(GLTF_Y_UP_TO_Z_UP)
    prepared = []
    requested_pitch = float(voxel_size_m)
    suggested_pitch = requested_pitch
    budget_failure = None
    for node in nodes:
        transform, geometry_name = scene.graph[node]
        mesh = scene.geometry[geometry_name].copy()
        if not isinstance(mesh, trimesh.Trimesh) or not len(mesh.faces):
            continue
        mesh.apply_transform(transform)
        mesh.apply_transform(rotation)
        mesh.merge_vertices(merge_tex=True, merge_norm=True)
        face_count = int(len(mesh.faces))
        if import_reads is not None:
            import_reads.source_part_mesh_loads += 1
            import_reads.source_mesh_faces_loaded += face_count
        triangle_count += face_count
        if triangle_count > MAX_TRIANGLES:
            raise WorldError(f"GLB exceeds the {MAX_TRIANGLES}-triangle import limit")
        part_id = _part_id(str(node), used_ids)
        reason, candidate, max_iter = _voxelization_budget(mesh, requested_pitch, part_id)
        if candidate > suggested_pitch:
            suggested_pitch = candidate
            budget_failure = f"{part_id}: {reason}"
        prepared.append((part_id, node, geometry_name, transform, mesh, max_iter))
    if budget_failure:
        raise WorldError(f"{budget_failure}. Try voxel_size_m={suggested_pitch!r} m for these parts; "
                         "this pitch passes the grid and subdivision estimates. Occupancy is checked during import.")

    for part_id, node, geometry_name, transform, mesh, max_iter in prepared:
        from ..topology.solid_topology import SolidTopology
        topology = SolidTopology.from_mesh(mesh)
        octree, closed, volume_classifiable = _voxelize_mesh(
            mesh, requested_pitch, part_id, MAX_TOTAL_VOXELS - voxel_count,
            topology=topology, max_iter=max_iter,
        )
        voxel_count += octree["occupied_cells"]
        if voxel_count > MAX_TOTAL_VOXELS:
            raise WorldError(f"GLB exceeds the {MAX_TOTAL_VOXELS}-voxel import limit")
        bounds = mesh.bounds
        for axis in range(3):
            all_minimum[axis] = min(all_minimum[axis], float(bounds[0, axis]))
            all_maximum[axis] = max(all_maximum[axis], float(bounds[1, axis]))
        parts.append({
            "part_id": part_id,
            "source_node": str(node),
            "source_mesh": str(geometry_name),
            "source_node_to_scene": transform.flatten().tolist(),
            "triangle_count": len(mesh.faces),
            "surface_evidence": {
                "representation": "source_triangle_candidates",
                "method": "subtriangle_aabb_overlap_v2",
                "candidate_coverage": "conservative",
                "face_index_space": "normalized_part_triangle_order",
                "coordinate_space": "asset_local",
            },
            "closed_mesh": closed,
            "solid_topology": topology.summary(),
            "occupancy_method": (
                "clear_component_shell_parity_v1" if volume_classifiable else "surface_coverage_only"
            ),
            "occupancy_semantics": (
                "solid_volume" if volume_classifiable else
                "unknown_volume" if closed else "observed_surface"
            ),
            "bounds_m": {"min": bounds[0].tolist(), "max": bounds[1].tolist()},
            "octree": octree,
        })
        grids = [build_projection_grid(mesh, spec) for spec in requested_grids if spec["part_id"] == node]
        if grids:
            parts[-1]["projection_grids"] = grids
    if not parts:
        raise WorldError("the selected GLB nodes contain no triangle meshes")
    # Rebase all part-local trees into one asset-local frame without changing their cell addresses.
    asset_origin = [0., 0., 0.] if preserve_origin else all_minimum
    for part in parts:
        for grid in part.get("projection_grids", []):
            grid["origin_m"] = [-float(origin) for origin in asset_origin]
        for key in ("min", "max"):
            part["bounds_m"][key] = [float(value - origin) for value, origin in zip(part["bounds_m"][key], asset_origin)]
        part["octree"]["origin_m"] = [
            float(value - origin) for value, origin in zip(part["octree"]["origin_m"], asset_origin)
        ]
    voxel_minimum = [math.inf, math.inf, math.inf]
    voxel_maximum = [-math.inf, -math.inf, -math.inf]
    for part in parts:
        tree = part["octree"]
        for node in tree["nodes"]:
            if node.get("state") not in ("solid", "boundary"):
                continue
            width = tree["root_size_m"] / (2 ** node["depth"])
            coordinate = _decode_morton(node["morton"], node["depth"])
            corner = [tree["origin_m"][axis] + coordinate[axis] * width for axis in range(3)]
            for axis in range(3):
                voxel_minimum[axis] = min(voxel_minimum[axis], corner[axis])
                voxel_maximum[axis] = max(voxel_maximum[axis], corner[axis] + width)
    manifest = {
        "asset_format": 2,
        "kind": "voxel_octree",
        "unit": "m",
        "up_axis": "Z",
        "source": {
            "format": "glTF 2.0 binary",
            **({"path": source_uri} if source_uri is not None else {}),
            "sha256": source_hash,
            "coordinate_system": "glTF Y-up converted to AnGrid Z-up by +90 degrees about X",
            "source_to_asset": [
                1, 0, 0, -asset_origin[0],
                0, 0, -1, -asset_origin[1],
                0, 1, 0, -asset_origin[2],
                0, 0, 0, 1,
            ],
        },
        "voxel_size_m": float(voxel_size_m),
        "finest_cell_size_m": float(voxel_size_m),
        "bounds_m": {"min": [v - origin for v, origin in zip(all_minimum, asset_origin)],
                     "max": [v - origin for v, origin in zip(all_maximum, asset_origin)]},
        "voxel_bounds_m": {
            "min": [float(value) for value in voxel_minimum],
            "max": [float(value) for value in voxel_maximum],
        },
        "parts": parts,
        "import_report": {
            "part_count": len(parts),
            "triangle_count": triangle_count,
            "voxel_count": voxel_count,
            **volume_counts(parts),
        },
        "source_blob_ref": "sha256:" + source_hash,
    }
    manifest["asset_ref"] = _asset_digest(manifest)
    validate_voxel_asset(manifest)
    if surface_faces is not None or refinement_meshes is not None:
        from ..assets.source_mesh import normalized_part_mesh
        for part in parts:
            if surface_faces is None and part["part_id"] not in refinement_meshes:
                continue
            mesh = normalized_part_mesh(scene, manifest, part)
            if surface_faces is not None:
                surface_faces[part["part_id"]] = mesh.vertices[mesh.faces]
            if refinement_meshes is not None and part["part_id"] in refinement_meshes:
                refinement_meshes[part["part_id"]] = mesh
    return manifest
