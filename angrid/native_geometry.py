"""Versioned, asset-local solid geometry for generated chairs and rectangular plates."""

from copy import deepcopy
import math

import numpy as np

from .dependencies import ParameterDependencyGraph
from .generators.chair import validate_chair_asset
from .native_shapes import (
    NATIVE_EVIDENCE, _bounds, _graph_hole_bounds, _hole_parameters, _plate_graph, _positive,
    _validated_hole_inputs, native_part_boxes, native_part_mesh, validate_native_part,
)
from .voxel_assets import (
    MAX_OCTREE_DEPTH, MAX_PART_GRID_CELLS, MAX_SURFACE_REFS_PER_ASSET, MAX_TOTAL_VOXELS,
    _asset_digest, _CellSet, _decode_morton, _make_octree, validate_native_recipe, validate_voxel_asset,
)
from .world import WorldError


def _triangle_bounds(part):
    return [(tuple(tri.min(axis=0)), tuple(tri.max(axis=0))) for tri in native_part_mesh(part).triangles]


def _previous_candidates(part, active_cells):
    # For an unrefined analytic part, candidate membership is exactly triangle-AABB
    # overlap on material cells. Faces sharing an AABB have the same candidate cells.
    face_bounds = _triangle_bounds(part)
    covered = {bounds: [] for bounds in face_bounds}
    for node in part["octree"]["nodes"]:
        if "surface_refs" in node:
            cell = tuple(_decode_morton(node["morton"], node["depth"]))
            if cell in active_cells:
                for bounds in {face_bounds[i] for i in node["surface_refs"]}:
                    covered[bounds].append(cell)
    return covered


def _void_cells(hole, low, high):
    return (np.all(low[:, :2] >= hole["min"][:2], axis=1)
            & np.all(high[:, :2] <= hole["max"][:2], axis=1))


def _surface_refs(part, cells, low, high, previous, stats):
    previous_cover = {}
    restored = np.empty(0, dtype=np.intp)
    if previous is not None:
        previous_cover = _previous_candidates(previous, set(cells))
        old_hole = previous["native_geometry"].get("hole_bounds_m")
        if old_hole is not None:
            restored = np.flatnonzero(_void_cells(old_hole, low, high))
    refs = {}
    count = 0
    reused_faces = 0
    for face_id, aabb in enumerate(_triangle_bounds(part)):
        minimum, maximum = aabb
        if aabb in previous_cover:
            # Reuse this face's spatial index, even if triangulation changed its
            # ordinal. Cells restored by narrowing the aperture need fresh tests.
            reused_faces += 1
            hits = previous_cover[aabb]
            if restored.size:
                hit_mask = (np.all(high[restored] >= minimum, axis=1) & np.all(low[restored] <= maximum, axis=1))
                hits = hits + [cells[i] for i in restored[hit_mask]]
        else:
            hit_mask = np.all(high >= minimum, axis=1) & np.all(low <= maximum, axis=1)
            hits = [cells[i] for i in np.flatnonzero(hit_mask)]
        count += len(hits)
        if count > MAX_SURFACE_REFS_PER_ASSET:
            raise WorldError("native geometry exceeds the surface reference budget")
        for cell in hits:
            refs.setdefault(cell, []).append(face_id)
    if stats is not None:
        stats.update(indexed_faces=part["triangle_count"], reused_face_coverage=reused_faces,
                     restored_cells=int(restored.size))
    return refs


def _part(part_id, bounds, pitch, dimensions, origin_cells, hole=None, previous=None, stats=None):
    limit = MAX_TOTAL_VOXELS if hole is None else MAX_PART_GRID_CELLS
    if math.prod(dimensions) > limit or max(dimensions) > (1 << MAX_OCTREE_DEPTH):
        raise WorldError(f"{part_id}: native geometry exceeds the grid budget")
    geometry = {"kind": "box_with_optional_through_hole", "bounds_m": bounds}
    if hole is not None:
        geometry["hole_bounds_m"] = hole
    part = {
        "part_id": part_id, "bounds_m": bounds, "native_geometry": geometry,
        "source_mesh": part_id, "closed_mesh": True, "occupancy_semantics": "solid_volume",
        "occupancy_method": "positive_volume_cell_overlap", "triangle_count": 12 if hole is None else 32,
        "surface_evidence": dict(NATIVE_EVIDENCE),
        "solid_topology": {"method": "analytic_rectilinear_solid", "volume_classifiable": True,
                           "reason": None, "shell_count": 1},
    }
    validate_native_part(part)
    origin = np.array(bounds["min"])
    grid = np.indices(dimensions).reshape(3, -1).T
    low, high = origin + grid * pitch, origin + (grid + 1) * pitch
    if hole is not None:
        # A through-hole owns no material. Cells cut by a wall still participate
        # in occupancy queries and carry the exact subcell wall for surface queries.
        removed = _void_cells(hole, low, high)
        grid, low, high = grid[~removed], low[~removed], high[~removed]
    if len(grid) > MAX_TOTAL_VOXELS:
        raise WorldError(f"{part_id}: native geometry exceeds the occupied voxel budget")
    cells = list(map(tuple, grid.tolist()))
    # The final boundary of a grid-aligned procedural chair may be expressed
    # as width - leg + leg in the grid and width in the analytic parameters.
    # Include the actual exterior in the face index at the final occupied cell.
    high = np.where(grid + 1 == dimensions, np.maximum(high, bounds["max"]), high)
    refs = _surface_refs(part, cells, low, high, previous, stats)
    indices = _CellSet(cells, refs.keys(), refs)
    part["octree"] = _make_octree(indices, pitch, origin.tolist(), closed=True)
    part["octree"]["origin_cells"] = list(origin_cells)
    return part


def _manifest(recipe, parts, pitch):
    bounds = _bounds((min(part["bounds_m"]["min"][i] for part in parts) for i in range(3)),
                     (max(part["bounds_m"]["max"][i] for part in parts) for i in range(3)))
    upper = [max(part["octree"]["origin_m"][i] + part["octree"]["dimensions_cells"][i] * pitch
                 for part in parts) for i in range(3)]
    manifest = {
        "asset_format": 2, "kind": "voxel_octree", "unit": "m", "up_axis": "Z",
        "source": {"format": "angrid_native"}, "recipe": recipe,
        "voxel_size_m": pitch, "finest_cell_size_m": pitch, "parts": parts,
        "bounds_m": bounds, "voxel_bounds_m": _bounds(bounds["min"], upper),
    }
    manifest["asset_ref"] = _asset_digest(manifest)
    return validate_voxel_asset(manifest)


def chair_to_voxel_asset(candidate):
    """Convert legacy generator output while keeping its six independent local parts."""
    validate_chair_asset(candidate)
    if candidate["voxel_grid"]["voxel_count"] > MAX_TOTAL_VOXELS:
        raise WorldError("chair exceeds the occupied voxel budget")
    pitch = candidate["voxel_grid"]["cell_size_m"]
    parts = []
    for entry in candidate["parts"]:
        geometry = entry["geometry"]
        grid = geometry["grid_bounds"]
        dimensions = [b - a for a, b in zip(grid["min"], grid["max_exclusive"])]
        parts.append(_part(entry["part_id"], deepcopy(geometry["bounds_m"]), pitch, dimensions, grid["min"]))
    return _manifest({"kind": "chair", "version": 1, "parameters": deepcopy(candidate["parameters"]),
                      "object_id": candidate["object"]["id"], "candidate_ref": candidate["asset_ref"]}, parts, pitch)


def _plate(recipe, hole_bounds=None, previous=None, stats=None):
    params = recipe["parameters"]
    upper = [params[key] for key in ("width_m", "depth_m", "thickness_m")]
    pitch = params["voxel_size_m"]
    ratios = [length / pitch for length in upper]
    if not all(math.isfinite(value) and value <= 1 << MAX_OCTREE_DEPTH for value in ratios):
        raise WorldError("plate exceeds the supported octree depth")
    dimensions = []
    for extent, ratio in zip(upper, ratios):
        n = max(1, math.ceil(ratio))
        if n > 1 and (n - 1) * pitch >= extent:
            n -= 1
        if n * pitch < extent:
            n += 1
        dimensions.append(n)
    bounds = _bounds((0.0, 0.0, 0.0), upper)
    part = _part("plate", bounds, pitch, dimensions, [0, 0, 0], hole_bounds, previous, stats)
    return _manifest(recipe, [part], pitch)


def generate_plate_asset(*, width_m=0.125, depth_m=0.125, thickness_m=0.015625, voxel_size_m=0.0078125):
    params = {name: _positive(value, name) for name, value in
              (("width_m", width_m), ("depth_m", depth_m), ("thickness_m", thickness_m), ("voxel_size_m", voxel_size_m))}
    if not 0 < math.prod(params[k] for k in ("width_m", "depth_m", "thickness_m")) < math.inf:
        raise WorldError("plate volume cannot be represented in cubic metres")
    return _plate({"kind": "plate", "version": 1, "parameters": params,
                   "dependency_graph": _plate_graph(params).to_dict()})


def set_plate_hole(asset, *, width_m, depth_m=None, center_m=None, stats=None):
    """Re-evaluate a single rectangular feature from the plate's original dimensions."""
    validate_voxel_asset(asset)
    recipe = asset.get("recipe", {})
    if recipe.get("kind") != "plate" or recipe.get("version") != 1:
        raise WorldError("a rectangular through-hole requires a native plate")
    params = recipe["parameters"]
    width = _positive(width_m, "width_m")
    depth = width if depth_m is None else _positive(depth_m, "depth_m")
    if center_m is None:
        center_m = recipe.get("hole", {}).get("center_m", [params["width_m"] / 2, params["depth_m"] / 2])
    inputs = _validated_hole_inputs(center_m, width, depth)
    graph = ParameterDependencyGraph.from_dict(recipe["dependency_graph"])
    changes = graph.set_parameters(inputs)
    if not changes["value_changes"]:
        return asset
    hole = _graph_hole_bounds(graph, params)
    new_recipe = {"kind": "plate", "version": 1, "parameters": deepcopy(params),
                  "base_asset_ref": recipe.get("base_asset_ref", asset["asset_ref"]),
                  "dependency_graph": graph.to_dict(),
                  "hole": {"width_m": width, "depth_m": depth, "center_m": list(map(float, center_m))}}
    # Exact clipped faces from a user-refined tree have a different candidate
    # definition. Rebuild from the native grid when consuming that representation.
    previous = None if asset.get("refinement_history") else asset["parts"][0]
    return _plate(new_recipe, hole, previous, stats)


def plate_hole_changes(before, after):
    """Receipt for the edited scalars and a bounded sample of changed octree records."""
    graph = ParameterDependencyGraph.from_dict(before["recipe"]["dependency_graph"])
    hole = after["recipe"]["hole"]
    receipt = graph.set_parameters(_hole_parameters(hole["center_m"], hole["width_m"], hole["depth_m"]))
    old, new = [{(n["depth"], n["morton"]): n for n in a["parts"][0]["octree"]["nodes"]}
                for a in (before, after)]
    changes = sorted(key for key in old.keys() | new.keys() if old.get(key) != new.get(key))
    receipt["octree_record_changes"] = {
        "before_asset_ref": before["asset_ref"], "after_asset_ref": after["asset_ref"], "part_id": "plate",
        "total": len(changes), "sample": [{"depth": d, "morton": m} for d, m in changes[:32]],
        "truncated": len(changes) > 32,
    }
    return receipt
