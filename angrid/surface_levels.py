"""Find source-vertex events and axis-aligned faces by descending an asset-local octree."""

import numpy as np

from .adaptive import octree_parts
from .source_mesh import load_source_part_mesh
from .voxel_assets import _cell_bounds
from .world import WorldError, finite_number


def survey_surface_levels(asset, source, part_id, *, axis="z", range_m=None, max_cells=100_000,
                          triangle_budget=100_000):
    """Report only original mesh vertices with an indexed incident face inside a closed leaf."""
    if axis not in ("x", "y", "z"):
        raise WorldError("axis must be x, y or z")
    if range_m is not None and (not isinstance(range_m, (tuple, list)) or len(range_m) != 2
                                or not all(map(finite_number, range_m)) or range_m[0] > range_m[1]):
        raise WorldError("range_m must contain ordered finite asset-local coordinates")
    for value in (max_cells, triangle_budget):
        if type(value) is not int or not 1 <= value <= 1_000_000:
            raise WorldError("max_cells and triangle_budget must be integers from 1 to 1000000")
    item = next(octree_parts(asset, part_id), None)
    if item is None:
        raise WorldError(f"unknown geometry part_id: {part_id}")
    _, tree, read = item
    part = next(p for p in asset["parts"] if p["part_id"] == part_id)
    dimension = "xyz".index(axis)
    lower, upper = range_m if range_m is not None else (-np.inf, np.inf)
    mesh = load_source_part_mesh(source, asset, part)
    if len(mesh.faces) != part["triangle_count"]:
        raise WorldError("source face count differs from recorded part")
    expected, witnessed = set(), set()
    levels, seen_faces = {}, set()
    pending = [(0, 0)]
    visited = pruned = boundary = candidates = 0
    reason = None
    while pending:
        if visited == max_cells:
            reason = "node_budget_reached"
            break
        depth, morton = pending.pop()
        visited += 1
        low, high = _cell_bounds(tree, depth, morton)
        if high[dimension] < lower or low[dimension] > upper:
            pruned += 1
            continue
        node = read(depth, morton)
        if node is None:
            raise WorldError("missing explicitly indexed octree node")
        if "child_mask" in node:
            pending.extend((depth + 1, 8 * morton + child) for child in reversed(range(8))
                           if node["child_mask"] & (1 << child))
            continue
        if node["state"] != "boundary":
            continue
        boundary += 1
        faces = node.get("surface_refs") or []
        if candidates + len(faces) > triangle_budget:
            reason = "leaf_face_reference_budget_reached"
            pending.append((depth, morton))
            break
        candidates += len(faces)
        indices = mesh.faces[faces]
        points = mesh.vertices[indices]
        values = points[:, :, dimension]
        in_range = (values >= lower) & (values <= upper)
        in_leaf = in_range & np.all((points >= low) & (points <= high), axis=2)
        expected.update(indices[in_range].tolist())
        witnessed.update(indices[in_leaf].tolist())
        seen_faces.update(faces)
        for row, column in zip(*np.nonzero(in_leaf)):
            value, face = float(values[row, column]), int(faces[row])
            if value not in levels:
                levels[value] = {"level_m": value, "positive_face_ids": set(), "negative_face_ids": set(),
                                 "witness": {"depth": depth, "morton": morton, "face_id": face,
                                             "vertex_m": points[row, column].tolist()}}
            if np.all(values[row] == value):
                normal = mesh.face_normals[face, dimension]
                if normal != 0:
                    orientation = "positive" if normal > 0 else "negative"
                    levels[value][orientation + "_face_ids"].add(face)
                    levels[value].setdefault(orientation + "_witness", {
                        "depth": depth, "morton": morton, "face_id": face,
                        "vertex_m": points[row, column].tolist()})
    coverage = (part.get("surface_evidence") or {}).get("candidate_coverage")
    indexed_count = part.get("indexed_surface_face_count")
    if indexed_count is None:
        indexed_count = len({face for node in tree["nodes"] for face in node.get("surface_refs", ())})
    if not reason and (coverage != "conservative" or indexed_count != part["triangle_count"]):
        reason = "incomplete_surface_index"
    if not reason and expected != witnessed:
        reason = "source_vertices_lack_leaf_witnesses"
    rows = [levels[key] for key in sorted(levels)]
    for row in rows:
        for sign in ("positive_face_ids", "negative_face_ids"):
            row[sign] = sorted(row[sign])
    return {"asset_ref": asset["asset_ref"], "part_id": part_id, "coordinate_space": "asset_local",
            "axis": axis, "range_m": range_m, "levels": rows, "complete": reason is None,
            "stop_reason": reason or "requested_domain_exhausted",
            "next_cell": dict(zip(("depth", "morton"), pending[-1])) if pending else None,
            "unvisited_cell_count": len(pending), "visited_cells": visited, "pruned_cells": pruned,
            "boundary_leaves": boundary, "tested_leaf_face_references": candidates,
            "distinct_candidate_faces": len(seen_faces), "witnessed_source_vertices": len(witnessed),
            "unwitnessed_candidate_vertices": len(expected - witnessed)}
