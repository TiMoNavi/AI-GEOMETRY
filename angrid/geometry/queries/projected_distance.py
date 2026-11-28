"""Bounded distance from a floor-plane line segment to projected source triangles."""

from fractions import Fraction
from functools import lru_cache
import math

from ..assets.adaptive import Frontier, IndexedAsset, classify_threshold, octree_parts
from ...core.rotation import IDENTITY, rotate_bounds, rotate_vector, valid_axes
from ..assets.source_mesh import load_source_part_mesh
from ..assets.voxel_assets import _cell_bounds, _coverage, validate_voxel_asset

from .queries import distance_interval
from ...core.errors import WorldError
from ...core.validation import finite_number


# Direct face bounds are cheaper than opening tree nodes on tiny parts.
_DIRECT_FACE_LIMIT = 32


def _number(value, label):
    if not finite_number(value):
        raise WorldError(f"{label} must contain finite metre coordinates")
    return Fraction(value)


def _point2(value, label):
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise WorldError(f"{label} must contain two floor-plane coordinates")
    return tuple(_number(component, label) for component in value)


def _cross(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _on_segment(point, start, end):
    return (_cross(start, end, point) == 0
            and min(start[0], end[0]) <= point[0] <= max(start[0], end[0])
            and min(start[1], end[1]) <= point[1] <= max(start[1], end[1]))


def _segments_intersect(a, b, c, d):
    abc, abd = _cross(a, b, c), _cross(a, b, d)
    cda, cdb = _cross(c, d, a), _cross(c, d, b)
    return ((abc == 0 and _on_segment(c, a, b))
            or (abd == 0 and _on_segment(d, a, b))
            or (cda == 0 and _on_segment(a, c, d))
            or (cdb == 0 and _on_segment(b, c, d))
            or ((abc < 0 < abd or abd < 0 < abc)
                and (cda < 0 < cdb or cdb < 0 < cda)))


def _segment_intersection_point(a, b, c, d):
    if _on_segment(c, a, b):
        return c
    if _on_segment(d, a, b):
        return d
    if _on_segment(a, c, d):
        return a
    if _on_segment(b, c, d):
        return b
    first = (b[0] - a[0], b[1] - a[1])
    second = (d[0] - c[0], d[1] - c[1])
    denominator = first[0] * second[1] - first[1] * second[0]
    offset = (c[0] - a[0], c[1] - a[1])
    parameter = (offset[0] * second[1] - offset[1] * second[0]) / denominator
    return tuple(a[axis] + parameter * first[axis] for axis in range(2))


def _inside_triangle(point, triangle):
    first, second, third = triangle
    if _cross(first, second, third) == 0:
        return any(_on_segment(point, a, b)
                   for a, b in ((first, second), (second, third), (third, first)))
    signs = (_cross(first, second, point), _cross(second, third, point),
             _cross(third, first, point))
    if all(sign >= 0 for sign in signs) or all(sign <= 0 for sign in signs):
        return True
    return False


def _point_segment_squared(point, start, end):
    vector = (end[0] - start[0], end[1] - start[1])
    length_squared = vector[0] * vector[0] + vector[1] * vector[1]
    if length_squared == 0:
        return sum((left - right) ** 2 for left, right in zip(point, start)), start
    parameter = sum((point[axis] - start[axis]) * vector[axis] for axis in range(2))
    parameter = min(Fraction(1), max(Fraction(0), parameter / length_squared))
    nearest = tuple(start[axis] + parameter * vector[axis] for axis in range(2))
    squared = sum((point[axis] - nearest[axis]) ** 2 for axis in range(2))
    return squared, nearest


def _triangle_distance_squared(gate, triangle):
    gate_start, gate_end = gate
    edges = ((triangle[0], triangle[1]), (triangle[1], triangle[2]),
             (triangle[2], triangle[0]))
    if _inside_triangle(gate_start, triangle):
        return Fraction(0), gate_start, gate_start
    if _inside_triangle(gate_end, triangle):
        return Fraction(0), gate_end, gate_end
    for edge_start, edge_end in edges:
        if _segments_intersect(gate_start, gate_end, edge_start, edge_end):
            point = _segment_intersection_point(gate_start, gate_end, edge_start, edge_end)
            return Fraction(0), point, point

    best = None
    for point in triangle:
        squared, gate_point = _point_segment_squared(point, gate_start, gate_end)
        candidate = (squared, point, gate_point)
        if best is None or squared < best[0]:
            best = candidate
    for gate_point in (gate_start, gate_end):
        for edge_start, edge_end in edges:
            squared, triangle_point = _point_segment_squared(gate_point, edge_start, edge_end)
            candidate = (squared, triangle_point, gate_point)
            if squared < best[0]:
                best = candidate
    return best


def _point_rectangle_squared(point, lower, upper):
    offsets = tuple(max(lower[axis] - point[axis], Fraction(0),
                        point[axis] - upper[axis]) for axis in range(2))
    return sum(offset * offset for offset in offsets)


def _segment_rectangle_lower_squared(gate, lower, upper):
    if gate[0][0] == gate[1][0] or gate[0][1] == gate[1][1]:
        # An axis-aligned segment is itself a (possibly degenerate) rectangle.
        gaps = (max(lower[i] - max(p[i] for p in gate), min(p[i] for p in gate) - upper[i], 0)
                for i in range(2))
        return sum(gap * gap for gap in gaps)
    corners = ((lower[0], lower[1]), (lower[0], upper[1]),
               (upper[0], lower[1]), (upper[0], upper[1]))
    rectangle_edges = (
        (corners[0], corners[1]), (corners[0], corners[2]),
        (corners[1], corners[3]), (corners[2], corners[3]),
    )
    if any(all(lower[axis] <= point[axis] <= upper[axis] for axis in range(2))
           for point in gate):
        return Fraction(0)
    if any(_segments_intersect(gate[0], gate[1], first, second)
           for first, second in rectangle_edges):
        return Fraction(0)
    candidates = [_point_rectangle_squared(point, lower, upper) for point in gate]
    candidates.extend(_point_segment_squared(corner, *gate)[0] for corner in corners)
    return min(candidates)


def _triangle_record(triangle, face_id, translation):
    if not isinstance(triangle, (list, tuple)) or len(triangle) != 3:
        raise WorldError(f"face {face_id}: expected three triangle vertices")
    projected = []
    for vertex in triangle:
        if not isinstance(vertex, (list, tuple)) or len(vertex) not in (2, 3):
            raise WorldError(f"face {face_id}: each vertex must have XY or XYZ coordinates")
        point = tuple(_number(component, f"face {face_id}") for component in vertex[:2])
        projected.append(tuple(point[axis] + translation[axis] for axis in range(2)))
    points = tuple(projected)
    lower = tuple(min(point[axis] for point in points) for axis in range(2))
    upper = tuple(max(point[axis] for point in points) for axis in range(2))
    return {"face_id": face_id, "triangle": points, "lower": lower, "upper": upper}


def _float_point(point):
    return [float(component) for component in point]


def _distance_result(lower_squared, upper_squared):
    lower = distance_interval(lower_squared)[0]
    upper = distance_interval(upper_squared)[1]
    return [lower, upper]


def query_projected_distance(triangles_m, face_ids, gate_segment_m, threshold_m, *,
                             triangle_budget=None, source_complete=False,
                             coordinate_space="asset_local", translation_m=(0, 0, 0)):
    """Measure a projected triangle union's distance to a floor-plane segment.

    The caller supplies actual source triangles, not voxel boxes. Face IDs must
    identify the faces in their source mesh. The source_complete argument
    defaults to false and is true only when the listed faces cover the complete
    geometry under measurement. An incomplete subset can prove contact, but its
    lower distance bound remains zero.

    The floor-plane is XY. translation_m applies the instance translation
    before projection. Use zero translation and describe the frame in
    coordinate_space when vertices are already in world coordinates.
    """
    if not isinstance(triangles_m, (list, tuple)) or not triangles_m:
        raise WorldError("triangles_m must contain at least one source triangle")
    if not isinstance(face_ids, (list, tuple)) or len(face_ids) != len(triangles_m):
        raise WorldError("face_ids must contain one stable ID per triangle")
    if any(type(face_id) is not int or face_id < 0 for face_id in face_ids):
        raise WorldError("face_ids must be non-negative integers")
    if len(set(face_ids)) != len(face_ids):
        raise WorldError("face_ids must be unique")
    if type(source_complete) is not bool:
        raise WorldError("source_complete must be a boolean assertion")
    if not isinstance(coordinate_space, str) or not coordinate_space.strip():
        raise WorldError("coordinate_space must be a non-empty string")
    gate, translation, triangle_budget = _query_options(
        gate_segment_m, translation_m, threshold_m, triangle_budget, len(triangles_m))

    records = [_triangle_record(triangle, face_id, translation)
               for triangle, face_id in zip(triangles_m, face_ids)]
    for record in records:
        record["lower_bound_squared"] = _segment_rectangle_lower_squared(
            gate, record["lower"], record["upper"])
    records.sort(key=lambda record: (record["lower_bound_squared"], record["face_id"]))

    result = _measure_records(records, gate, threshold_m, translation_m, triangle_budget,
                              source_complete, coordinate_space, len(records))
    result.update(search_method="direct", visited_nodes=0,
                  triangles_preprocessed_for_bounds=len(records),
                  triangle_budget_scope="exact_triangle_distance_tests; all listed faces get AABB bounds")
    return result


def _query_options(gate_segment_m, translation_m, threshold_m, triangle_budget, count):
    if (not isinstance(translation_m, (list, tuple)) or len(translation_m) != 3
            or any(not finite_number(value) for value in translation_m)):
        raise WorldError("translation_m must contain three finite metre coordinates")
    translation = tuple(Fraction(value) for value in translation_m[:2])
    if not isinstance(gate_segment_m, (list, tuple)) or len(gate_segment_m) != 2:
        raise WorldError("gate_segment_m must contain two XY endpoints")
    gate = tuple(_point2(point, "gate_segment_m") for point in gate_segment_m)
    if not finite_number(threshold_m) or threshold_m < 0:
        raise WorldError("threshold_m must be a finite non-negative distance")
    if triangle_budget is None:
        triangle_budget = count
    if type(triangle_budget) is not int or triangle_budget < 1:
        raise WorldError("triangle_budget must be a positive integer")

    return gate, translation, triangle_budget


def _measure_records(records, gate, threshold_m, translation_m, triangle_budget, source_complete,
                     coordinate_space, count):
    best = None
    best_face_id = None
    visited = 0
    lower = None
    for record in records:
        lower = record["lower_bound_squared"]
        if best is not None and lower >= best[0]:
            stop_reason = ("aabb_lower_bound_proved_minimum" if source_complete else
                           "aabb_lower_bound_proved_candidate_minimum")
            break
        if visited >= triangle_budget:
            stop_reason = "triangle_budget_reached"
            break
        if "face_id" not in record:
            # Let the search stop on the next node's bound before opening it.
            continue
        candidate = _triangle_distance_squared(gate, record["triangle"])
        visited += 1
        if best is None or candidate[0] < best[0]:
            best = candidate
            best_face_id = record["face_id"]
        if best[0] == 0:
            stop_reason = "projected_contact_witness"
            break
    else:
        stop_reason = "all_source_triangles_tested" if source_complete else "candidate_subset_exhausted"
        lower = None

    if best is None:
        raise WorldError("distance query did not test any source triangle")
    upper_squared, best_triangle_point, best_gate_point = best
    lower_squared = upper_squared if lower is None else min(lower, upper_squared)
    if not source_complete:
        lower_squared = Fraction(0)
    exact = lower_squared == upper_squared
    meets_threshold = classify_threshold(lower_squared, upper_squared, Fraction(threshold_m) ** 2)

    return {
        "metric": "xy_projection_union_to_segment_distance",
        "unit": "m",
        "distance_interval_m": _distance_result(lower_squared, upper_squared),
        "distance_exact": exact,
        "threshold_m": threshold_m,
        "predicate": "distance_at_least_threshold_inclusive",
        "meets_threshold": meets_threshold,
        "verdict": ("meets_threshold" if meets_threshold is True else
                    "below_threshold" if meets_threshold is False else "undetermined"),
        "coordinate_space": coordinate_space,
        "projection_plane": "XY_floor_plane",
        "translation_m": list(translation_m),
        "source_complete": source_complete,
        "source_completeness_basis": "caller_assertion",
        "triangles_available": count,
        "triangles_tested": visited,
        "triangle_budget": triangle_budget,
        "stop_reason": stop_reason,
        "witness": {
            "face_id": best_face_id,
            "triangle_point_xy_m": _float_point(best_triangle_point),
            "gate_point_xy_m": _float_point(best_gate_point),
        },
        "gate_segment_xy_m": [_float_point(point) for point in gate],
    }


def _indexed_coverage(part):
    count = part.get("indexed_surface_face_count")
    if count is None:
        count = len({face for node in part["octree"]["nodes"] for face in node.get("surface_refs", ())})
    return _coverage(part, count) == "conservative_complete"


def _octree_face_records(asset, parts, load_mesh, offsets, gate, translation, axes, stats):
    # Nodes bound the projection of the *surface portion in the cell*. A source
    # face may occur in many leaves. On its first visit schedule its full triangle
    # using its own AABB, and evaluate it only once across all those leaves.
    candidates = Frontier()
    readers = {name: (tree, read) for name, tree, read in octree_parts(asset) if name in offsets}
    gate_local = tuple(tuple(point[i] - translation[i] for i in range(2)) for point in gate)
    seen = set()
    source_transform = asset["source"].get("source_to_asset", ())
    origin_scale = max((abs(source_transform[i]) for i in (3, 7, 11) if i < len(source_transform)), default=0.)
    padding = {name: 16 * math.ulp(max(origin_scale, tree["root_size_m"],
                                        *(abs(x) for x in tree["origin_m"])))
               for name, (tree, _) in readers.items()}

    @lru_cache(maxsize=2048)
    def node_bound(x0, y0, x1, y1, pad):
        # Widen at the scale of the original rebasing, before applying the exact pose.
        low = (Fraction(x0) - pad, Fraction(y0) - pad)
        high = (Fraction(x1) + pad, Fraction(y1) + pad)
        return _segment_rectangle_lower_squared(gate_local, low, high)

    def push_node(name, depth, morton):
        tree, _ = readers[name]
        low, high = rotate_bounds(axes, *_cell_bounds(tree, depth, morton))
        bound = node_bound(low[0], low[1], high[0], high[1], Fraction(padding[name]))
        candidates.push(bound, (name, depth, morton, None))

    for part in parts:
        push_node(part["part_id"], 0, 0)
    while candidates:
        bound, (name, depth, morton, face) = candidates.pop()
        if face is not None:
            face["lower_bound_squared"] = bound
            yield face
            continue
        yield {"lower_bound_squared": bound}
        _, read = readers[name]
        node = read(depth, morton)
        if node is None:
            raise WorldError(f"{name}: missing indexed octree child")
        stats["visited_nodes"] += 1
        if "child_mask" in node:
            for octant in range(8):
                if node["child_mask"] & (1 << octant):
                    push_node(name, depth + 1, morton * 8 + octant)
            continue
        for face_id in node.get("surface_refs", ()):
            global_id = offsets[name] + face_id
            if global_id in seen:
                continue
            seen.add(global_id)
            mesh = load_mesh(name)
            vertices = [rotate_vector(axes, vertex) for vertex in mesh.vertices[mesh.faces[face_id]].tolist()]
            record = _triangle_record(vertices, global_id, translation)
            face_bound = _segment_rectangle_lower_squared(gate, record["lower"], record["upper"])
            stats["triangles_preprocessed_for_bounds"] += 1
            candidates.push(face_bound, (name, depth, morton, record))


def _boundary_edges(geometry):
    """Yield the boundary in the ambient plane, including isolated points and lines."""
    if geometry.is_empty:
        return
    if geometry.geom_type == "Polygon":
        yield from _boundary_edges(geometry.exterior)
        for ring in geometry.interiors:
            yield from _boundary_edges(ring)
    elif hasattr(geometry, "geoms"):
        for part in geometry.geoms:
            yield from _boundary_edges(part)
    else:
        coords = list(geometry.coords)
        if len(coords) == 1:
            yield coords[0], coords[0]
        else:
            yield from zip(coords, coords[1:])


def _measure_boundary(region, asset, source_bytes, parts, gate, threshold, translation, axes):
    from .geometry_footprint import project_surface

    result = dict(region, metric="xy_projection_boundary_to_segment_distance",
                  projection_target="boundary")
    # A closest point on a closed set to a disjoint segment lies on its boundary.
    if region["distance_exact"] and region["distance_interval_m"][0] > 0:
        result["boundary_basis"] = "positive_separation_proves_boundary_witness"
        result["witness"] = dict(region["witness"], boundary_point_xy_m=region["witness"]["triangle_point_xy_m"])
        return result
    count = region["source_triangle_count"]
    result["triangle_budget_scope"] = "limit for region search and limit for complete silhouette construction"
    if count > region["triangle_budget"]:
        # Even a face containing the gate may be buried in the union. Its point
        # cannot witness a boundary upper bound. Bound any silhouette point by the box.
        extent_squared = 0
        for part in parts:
            box = part["bounds_m"]
            low, high = rotate_bounds(axes, box["min"], box["max"])
            far = [max(abs(Fraction(edge[i]) + Fraction(translation[i]) - Fraction(gate[0][i]))
                       for edge in (low, high)) for i in range(2)]
            extent_squared = max(extent_squared, sum(value ** 2 for value in far))
        low, high = region["distance_interval_m"][0], _distance_result(0, extent_squared)[1]
        decision = True if low >= threshold else False if high < threshold else None
        result.update(distance_interval_m=[low, high], distance_exact=False, meets_threshold=decision,
                      verdict="meets_threshold" if decision else "below_threshold" if decision is False else "undetermined",
                      witness=None, stop_reason="boundary_overlay_budget_reached",
                      boundary_basis="source_bounds", boundary_triangles_projected=0)
        return result
    # Build in the instance frame and translate the resulting edges exactly in
    # the segment query. Internal triangulation seams disappear during union.
    geometry, _, _ = project_surface(asset, source_bytes, part_ids=[p["part_id"] for p in parts],
                                     rotation_axes=axes)
    if result["search_method"] == "octree":
        result["search_method"] = "mixed"
    edges = [[a, b, a] for a, b in _boundary_edges(geometry)]
    measured = query_projected_distance(edges, list(range(len(edges))), gate, threshold,
                                        translation_m=translation, source_complete=True)
    for key in ("distance_interval_m", "distance_exact", "meets_threshold", "verdict"):
        result[key] = measured[key]
    hit = measured["witness"]
    result.update(witness={"boundary_edge_index": hit["face_id"], "boundary_point_xy_m": hit["triangle_point_xy_m"],
                           "gate_point_xy_m": hit["gate_point_xy_m"]},
                  boundary_basis="GEOS_binary64_union_then_rational_distance_on_returned_edges",
                  stop_reason="complete_projection_boundary_measured", boundary_triangles_projected=count,
                  boundary_edges_tested=measured["triangles_tested"])
    return result


def query_asset_projected_distance(asset, source_bytes, part_id=None, gate_segment_m=None, threshold_m=None, *,
                                   translation_m=(0, 0, 0), triangle_budget=None, rotation_axes=IDENTITY,
                                   projection_target="region"):
    """Use all hash-verified source faces of selected parts in a GLB asset.

    Traverse trusted octree coverage for larger parts. Small workloads and older
    assets without complete spatial evidence use the direct face-AABB search.
    """
    if projection_target not in ("region", "boundary"):
        raise WorldError("projection_target must be region or boundary")
    if not valid_axes(rotation_axes):
        raise WorldError("rotation_axes must specify a proper rotation")
    if not isinstance(asset, IndexedAsset):
        validate_voxel_asset(asset)
    if part_id is None:
        parts = asset["parts"]
    elif isinstance(part_id, str) and part_id.strip():
        part_ids = [part_id]
        parts = [item for item in asset["parts"] if item["part_id"] in part_ids]
        if not parts:
            raise WorldError(f"unknown geometry part_id: {part_id}")
    elif (isinstance(part_id, (list, tuple)) and part_id
          and all(isinstance(name, str) and name.strip() for name in part_id)
          and len(part_id) == len(set(part_id))):
        by_id = {item["part_id"]: item for item in asset["parts"]}
        missing = set(part_id) - set(by_id)
        if missing:
            raise WorldError(f"unknown geometry part_ids: {sorted(missing)}")
        parts = [by_id[name] for name in part_id]
    else:
        raise WorldError("part_id must be a part ID, a unique list of part IDs, or None")

    offsets = {}
    count = 0
    for part in parts:
        name = part["part_id"]
        offsets[name] = count
        count += part["triangle_count"]

    part_by_name = {part["part_id"]: part for part in parts}

    @lru_cache(maxsize=None)
    def load_mesh(name):
        return load_source_part_mesh(source_bytes, asset, part_by_name[name])

    frame = "asset_local_source_triangles"
    if count > _DIRECT_FACE_LIMIT and all(_indexed_coverage(part) for part in parts):
        gate, translation, budget = _query_options(gate_segment_m, translation_m, threshold_m, triangle_budget, count)
        stats = {"visited_nodes": 0, "triangles_preprocessed_for_bounds": 0}
        candidates = _octree_face_records(asset, parts, load_mesh, offsets, gate, translation, rotation_axes, stats)
        result = _measure_records(candidates, gate, threshold_m, translation_m, budget, True, frame, count)
        result.update(stats, search_method="octree",
                      triangle_budget_scope="exact_triangle_distance_tests; bounds evaluated on visited nodes and faces")
    else:
        triangles = []
        for part in parts:
            for triangle in load_mesh(part["part_id"]).triangles.tolist():
                triangles.append([rotate_vector(rotation_axes, vertex) for vertex in triangle])
        result = query_projected_distance(triangles, list(range(count)), gate_segment_m, threshold_m,
                                          triangle_budget=triangle_budget, source_complete=True,
                                          coordinate_space=frame, translation_m=translation_m)

    witness = result["witness"]
    name = next(name for name in reversed(offsets) if offsets[name] <= witness["face_id"])
    witness.update(part_id=name, source_face_id=witness["face_id"] - offsets[name])
    result.update({
        "asset_ref": asset["asset_ref"],
        "part_id": part_id if isinstance(part_id, str) else None,
        "part_ids": [part["part_id"] for part in parts],
        "source_triangle_count": count,
        "rotation_axes": list(rotation_axes),
        "parts_decoded": load_mesh.cache_info().misses,
        "source_blob_sha256_verified": asset["source"].get("sha256") if asset.get("source_blob_ref") else None,
        "source_completeness_basis": ("native_analytic_boundary_all_faces"
                                      if asset["source"].get("format") == "angrid_native"
                                      else "hash_verified_source_mesh_all_faces"),
    })
    if projection_target == "boundary":
        return _measure_boundary(result, asset, source_bytes, parts, gate_segment_m, threshold_m,
                                 translation_m, rotation_axes)
    return dict(result, projection_target="region")
