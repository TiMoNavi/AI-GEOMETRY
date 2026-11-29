"""Classify the eight children of one source-backed octree boundary cell."""

from ...core.errors import WorldError
from .voxel_assets import MAX_OCTREE_DEPTH, MAX_SURFACE_REFS_PER_ASSET, _cell_bounds
from ..spatial.surface_patches import clip_triangle_to_box


def split_boundary_cell(tree, parent, triangles, triangle_lower, triangle_upper, *,
                        classify_clear_point=None, triangle_budget=None,
                        existing_surface_refs=None,
                        max_surface_refs=MAX_SURFACE_REFS_PER_ASSET):
    """Return a classified eight-cell split without mutating the input tree.

    ``triangle_tests_charged`` reserves one test for every source-face candidate
    whose AABB overlaps a child. ``triangle_tests_evaluated`` counts the exact
    triangle-box clips actually run. A triangle-test budget stop returns no
    classifications. A surface-reference budget stop includes the classifications
    but marks them uncommittable. The input tree and parent are never mutated.
    """
    depth, morton = parent.get("depth"), parent.get("morton")
    if (type(depth) is not int or type(morton) is not int or depth < 0
            or morton < 0 or morton >= (1 << (3 * depth))):
        raise WorldError("boundary cell requires a valid non-negative Morton address")
    if depth >= MAX_OCTREE_DEPTH:
        return _result(0, 0, 0, 0, None, "depth_limit")
    if parent.get("state") != "boundary" or "child_mask" in parent:
        raise WorldError("the requested address must name a stored boundary leaf")
    if not isinstance(parent.get("surface_refs"), list) or not parent["surface_refs"]:
        raise WorldError("boundary cell requires source triangle references")
    if type(triangle_budget) is not int and triangle_budget is not None:
        raise WorldError("triangle_budget must be a non-negative integer")
    if triangle_budget is not None and triangle_budget < 0:
        raise WorldError("triangle_budget must be a non-negative integer")
    if type(max_surface_refs) is not int or max_surface_refs < 0:
        raise WorldError("max_surface_refs must be a non-negative integer")

    import numpy as np

    refs = np.asarray(parent["surface_refs"], dtype=np.int64)
    triangles = np.asarray(triangles)
    triangle_lower = np.asarray(triangle_lower)
    triangle_upper = np.asarray(triangle_upper)
    if (triangles.ndim != 3 or triangles.shape[1:] != (3, 3)
            or triangle_lower.shape != (len(triangles), 3)
            or triangle_upper.shape != (len(triangles), 3)
            or np.any(refs < 0) or np.any(refs >= len(triangles))):
        raise WorldError("source triangle arrays do not match boundary references")

    default = tree["default_leaf_state"]
    boxes = []
    for octant in range(8):
        child_morton = morton * 8 + octant
        lower, upper = _cell_bounds(tree, depth + 1, child_morton)
        center = tuple(a + (b - a) / 2 for a, b in zip(lower, upper))
        if any(not a < c < b for a, c, b in zip(lower, center, upper)):
            return _result(8, 0, 0, 0, None, "coordinate_precision")
        boxes.append((child_morton, lower, upper, center))

    candidate_refs = []
    candidate_tests = 0
    referenced_lower = triangle_lower[refs]
    referenced_upper = triangle_upper[refs]
    for _, lower, upper, _ in boxes:
        child_lower = np.asarray(lower)
        child_upper = np.asarray(upper)
        mask = np.all(referenced_lower <= child_upper, axis=1)
        mask &= np.all(referenced_upper >= child_lower, axis=1)
        candidates = refs[mask].tolist()
        candidate_refs.append(candidates)
        candidate_tests += len(candidates)

    if triangle_budget is not None and candidate_tests > triangle_budget:
        return _result(8, 0, 0, candidate_tests, None, "triangle_test_budget")

    children = []
    exact_tests = 0
    for (child_morton, lower, upper, center), candidates in zip(boxes, candidate_refs):
        hits = []
        for face_id in candidates:
            exact_tests += 1
            if clip_triangle_to_box(triangles[face_id], lower, upper) is not None:
                hits.append(face_id)
        if hits:
            child = {"state": "boundary", "surface_refs": hits}
        else:
            classification = classify_clear_point(center) if classify_clear_point is not None else "unknown"
            state = {"solid": "solid", "empty": "empty"}.get(classification, "unknown")
            child = {"state": state}
        children.append({"depth": depth + 1, "morton": child_morton, **child})

    if existing_surface_refs is not None:
        if type(existing_surface_refs) is not int or existing_surface_refs < len(parent["surface_refs"]):
            raise WorldError("existing_surface_refs must include the parent references")
        replacement_ref_count = sum(len(child.get("surface_refs", ())) for child in children)
        updated_ref_count = existing_surface_refs - len(parent["surface_refs"]) + replacement_ref_count
        if updated_ref_count > max_surface_refs:
            return _result(8, exact_tests, candidate_tests, candidate_tests, children,
                           "asset_reference_budget")

    return _result(8, exact_tests, candidate_tests, candidate_tests, children, None)


def _result(child_tests, exact_tests, charged_tests, required_tests, children, stop_reason):
    return {
        "child_tests": child_tests,
        "triangle_tests_evaluated": exact_tests,
        "triangle_tests_charged": charged_tests,
        "candidate_triangle_tests_required": required_tests,
        "children": children,
        "stop_reason": stop_reason,
    }
