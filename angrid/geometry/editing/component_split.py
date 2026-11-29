"""Separate disconnected source surfaces, keeping a material body's cavity shells with it."""

import numpy as np
import trimesh

from ...core.errors import WorldError
from ..assets.source_mesh import load_source_part_mesh
from ..assets.volume import volume_counts
from ..assets.voxel_assets import MAX_TOTAL_VOXELS, _asset_digest, validate_voxel_asset
from ..io.glb_voxelization import _voxelization_budget, _voxelize_mesh
from ..io.projected_grid import build_projection_grid
from ..queries.geometry_inspection import _part_occupied_bounds
from ..topology.solid_topology import DEFAULT_PAIR_BUDGET, SolidTopology
from .part_editing import _subset


def _material_groups(topology, source_faces):
    cavities = {}
    for shell in topology.shells:
        if shell.nesting_depth % 2:
            cavities.setdefault(shell.parent_shell_id, []).append(shell.face_ids)
    groups = []
    for shell in topology.shells:
        if shell.nesting_depth % 2 == 0:
            holes = cavities.get(shell.shell_id, [])
            ids = np.sort(np.concatenate([shell.face_ids, *holes]))
            groups.append((source_faces[ids], "solid_body", len(holes)))
    return groups


def _face_groups(mesh):
    topology = SolidTopology.from_mesh(mesh)
    if topology.volume_classifiable:
        return _material_groups(topology, np.arange(len(mesh.faces)))
    # Touching walls and open sheets can make a whole assembly unclassifiable.
    # Only a closed shell whose bounds enclose another closed shell can own its
    # cavity. Keep ambiguous possible cavities grouped; other faces can still
    # be inspected and moved by their edge-connected source surface.
    groups = [(s.face_ids, "open_surface", 0) for s in topology.shells if not s.closed]
    closed = [s for s in topology.shells if s.closed]
    if not closed:
        return groups
    if len(closed) * (len(closed) - 1) // 2 > DEFAULT_PAIR_BUDGET:
        raise WorldError("closed-shell nesting exceeds the topology pair budget")
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    mins, maxs = np.asarray([shell.bounds for shell in closed]).transpose(1, 0, 2)
    rows, cols = [], []
    for i in range(len(closed)):
        contains = (mins[:i] >= mins[i]).all(axis=1) & (maxs[:i] <= maxs[i]).all(axis=1)
        inside = (mins[:i] <= mins[i]).all(axis=1) & (maxs[:i] >= maxs[i]).all(axis=1)
        neighbours = np.flatnonzero(contains | inside)
        rows.extend([i] * len(neighbours))
        cols.extend(neighbours)
    graph = coo_matrix((np.ones(len(rows), dtype=bool), (rows, cols)), shape=(len(closed), len(closed)))
    count, labels = connected_components(graph, directed=False)
    for indices in np.split(np.argsort(labels, kind="stable"), np.cumsum(np.bincount(labels))[:count-1]):
        ids = np.sort(np.concatenate([closed[i].face_ids for i in indices]))
        region = trimesh.Trimesh(vertices=mesh.vertices, faces=mesh.faces[ids], process=False)
        nesting = SolidTopology.from_mesh(region)
        if nesting.volume_classifiable:
            groups.extend(_material_groups(nesting, ids))
        else:
            groups.append((ids, "unresolved_closed_surface", None))
    return groups


def _candidate_meshes(asset, source, part_id):
    if asset["source"]["format"] != "glTF 2.0 binary":
        raise WorldError("source component splitting requires an archived GLB mesh")
    original = next((part for part in asset["parts"] if part["part_id"] == part_id), None)
    if original is None:
        raise WorldError(f"unknown geometry part_id: {part_id}")
    mesh = load_source_part_mesh(source, asset, original)
    groups = sorted(_face_groups(mesh), key=lambda group: group[0][0])
    for ids, kind, cavity_count in groups:
        vertex_ids, indices = np.unique(mesh.faces[ids].ravel(), return_inverse=True)
        piece = trimesh.Trimesh(vertices=mesh.vertices[vertex_ids], faces=indices.reshape(-1, 3), process=False)
        summary = {"component_id": f"{part_id}:edge-group:{int(ids[0])}", "kind": kind, "cavity_count": cavity_count,
                   "face_count": len(ids), "bounds_m": {"min": piece.bounds[0].tolist(), "max": piece.bounds[1].tolist()}}
        yield original, ids, piece, summary


def preview_split_components(asset, source, part_id):
    components = [summary for _, _, _, summary in _candidate_meshes(asset, source, part_id)]
    return {"asset_ref": asset["asset_ref"], "part_id": part_id, "coordinate_space": "asset_local",
            "connectivity": "shared_source_edge", "closed_body_grouping": "even_odd_shell_nesting",
            "interpretation": "component_count counts candidate mesh groups. Touching objects may share a group "
                              "and one object may span several groups. For identification, compare cross-sections "
                              "with geometry-measure-section or inspect source faces in a selected boundary leaf "
                              "with geometry-read-cell-surface (include_diagnostics=true).",
            "component_count": len(components), "can_split": len(components) >= 2, "components": components}


def split_components(asset, source, part_id):
    candidates = list(_candidate_meshes(asset, source, part_id))
    if len(candidates) < 2:
        raise WorldError("the part has one connected body or surface; inspect a local face region to detach a feature")
    original = candidates[0][0]
    prior_ids = original.get("component_source", {}).get("source_face_ids")
    pitch = asset["voxel_size_m"]
    built = []
    for _, ids, piece, summary in candidates:
        topology = SolidTopology.from_mesh(piece)
        reason, suggested, max_iter = _voxelization_budget(piece, pitch, part_id)
        if reason:
            raise WorldError(f"{part_id}: {reason}; try voxel_size_m={suggested} m")
        tree, closed, classifiable = _voxelize_mesh(piece, pitch, part_id, MAX_TOTAL_VOXELS,
                                                     topology=topology, max_iter=max_iter)
        tree["origin_m"] = [float(coord) for coord in tree["origin_m"]]
        if summary["kind"] == "solid_body" and not classifiable:
            raise WorldError("a separated body could not be classified as a solid")
        source_ids = ids.tolist() if prior_ids is None else [prior_ids[i] for i in ids]
        part = {key: original[key] for key in ("part_id", "source_node", "source_mesh", "source_node_to_scene")}
        # The same binary64 source coordinates are used here, on reload, and in indexed queries.
        part.update(triangle_count=len(ids), bounds_m=summary["bounds_m"],
                    octree=tree, closed_mesh=closed, solid_topology=topology.summary(),
                    surface_evidence={"representation": "source_triangle_candidates", "method": "subtriangle_aabb_overlap_v2",
                                      "coordinate_space": "asset_local", "face_index_space": "normalized_part_triangle_order",
                                      "candidate_coverage": "conservative"},
                    occupancy_method="clear_component_shell_parity_v1" if classifiable else "surface_coverage_only",
                    occupancy_semantics="solid_volume" if classifiable else "unknown_volume" if closed else "observed_surface",
                    component_source={"parent_asset_ref": asset["asset_ref"], "component_id": summary["component_id"],
                                      "source_face_ids": source_ids})
        if original.get("projection_grids"):
            part["projection_grids"] = [build_projection_grid(piece, grid) for grid in original["projection_grids"]]
        if "cut_provenance" in original:
            previous = original["cut_provenance"]
            lineage = dict(previous)
            for key in ("parent", "first_traced_input"):
                if key in previous:
                    inputs = previous[key]
                    lineage[key] = {**inputs, "source_face_ids": [inputs["source_face_ids"][i] for i in ids]}
            part["cut_provenance"] = lineage
        manifest = {key: asset[key] for key in ("asset_format", "kind", "unit", "up_axis", "source", "source_blob_ref")}
        manifest.update(parts=[part], voxel_size_m=pitch, finest_cell_size_m=pitch, bounds_m=part["bounds_m"],
                        voxel_bounds_m=_part_occupied_bounds(part),
                        import_report={"part_count": 1, "triangle_count": len(ids), "voxel_count": tree["occupied_cells"],
                                       **volume_counts([part])})
        manifest["asset_ref"] = _asset_digest(manifest)
        built.append(({**summary, "asset_ref": manifest["asset_ref"]}, validate_voxel_asset(manifest), piece.triangles))
    remainder = _subset(asset, [part for part in asset["parts"] if part is not original])
    return built, remainder[0] if remainder else None
