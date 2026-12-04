"""Best-first minimum unsigned distance between two source surfaces."""

from fractions import Fraction
from functools import lru_cache

from ..assets.adaptive import Frontier, classify_threshold
from ..spatial.primitives import _box_extent, _distance_squared, _triangle_pair
from ..spatial.oriented_box import BoxFrame, occupied_world_bounds
from ..assets.source_surfaces import source_surface
from ..assets.source_mesh import load_source_part_mesh
from ..assets.voxel_assets import _cell_bounds
from .queries import DEFAULT_MAX_CELLS, MAX_CELLS, distance_interval
from ...core.errors import WorldError
from ...core.validation import finite_number
from ...core.world import geometry_world, require_entity


def _coarse_bounds(entity, part_id, assets, root):
    if not entity.get("geometry_ref"):
        return root.bounds
    frame = BoxFrame(entity)
    envelopes = []
    for part in assets[entity["geometry_ref"]]["parts"]:
        if part_id is not None and part["part_id"] != part_id:
            continue
        tree = part["octree"]
        low, high = _cell_bounds(tree, 0, 0)
        # Some archives round the lattice endpoints differently during rebasing.
        # Include recorded geometry extrema, then widen before the exact pose.
        source = part.get("bounds_m", {})
        box = {"min": tuple(map(min, low, source.get("min", low))),
               "max": tuple(map(max, high, source.get("max", high)))}
        envelopes.append(occupied_world_bounds(frame, tree, box))
    return tuple(tuple(extreme(box[end][axis] for box in envelopes) for axis in range(3))
                 for end, extreme in enumerate((min, max)))


def query_surface_clearance(world, entity_a_id, entity_b_id, *, part_a_id=None, part_b_id=None,
                            query_options=None, geometry_assets=None, source_loader=None, _suspend=None):
    """Search source boundary triangles, including boundaries of enclosed objects."""
    search = prepare_surface_clearance(world, entity_a_id, entity_b_id, part_a_id=part_a_id, part_b_id=part_b_id,
                                       query_options=query_options, geometry_assets=geometry_assets,
                                       source_loader=source_loader, _suspend=_suspend)
    options = query_options or {}
    return search(options.get("max_cells", DEFAULT_MAX_CELLS), options.get("triangle_budget", DEFAULT_MAX_CELLS))


def prepare_surface_clearance(world, entity_a_id, entity_b_id, *, part_a_id=None, part_b_id=None,
                              query_options=None, geometry_assets=None, source_loader=None, _suspend=None,
                              indexed_only=False, initial_faces=None):
    world = geometry_world(world)
    options = {} if query_options is None else query_options
    if not isinstance(options, dict) or set(options) - {
        "source_policy", "threshold_m", "max_cells", "triangle_budget", "epsilon_m"
    }:
        raise WorldError("invalid source surface query options")
    threshold = options.get("threshold_m")
    epsilon = options.get("epsilon_m")
    if threshold is not None and (not finite_number(threshold) or threshold < 0):
        raise WorldError("threshold_m must be finite and non-negative")
    if epsilon is not None and (not finite_number(epsilon) or epsilon <= 0):
        raise WorldError("epsilon_m must be finite and positive")
    threshold_sq = Fraction(threshold) ** 2 if threshold is not None else None
    max_cells = options.get("max_cells", DEFAULT_MAX_CELLS)
    default_triangles = options.get("triangle_budget", DEFAULT_MAX_CELLS)
    for value in (max_cells, default_triangles):
        if type(value) is not int or not 1 <= value <= MAX_CELLS:
            raise WorldError(f"query budgets must be integers between 1 and {MAX_CELLS}")
    if entity_a_id == entity_b_id and (part_a_id is None or part_b_id is None or part_a_id == part_b_id):
        raise WorldError("the two geometry targets must be distinct")
    assets = geometry_assets or {}

    @lru_cache(maxsize=8)
    def load_mesh(ref, name):
        asset = assets[ref]
        part = next(part for part in asset["parts"] if part["part_id"] == name)
        if part.get("native_geometry"):
            return load_source_part_mesh(b"", asset, part)
        if source_loader is None:
            raise WorldError("original geometry is required for source surface distance")
        return load_source_part_mesh(source_loader(ref), asset, part)

    first, second = require_entity(world, entity_a_id), require_entity(world, entity_b_id)
    def roots(prefer_bvh):
        return (source_surface(world, entity, part_id, assets, load_mesh, indexed_only=indexed_only,
                               prefer_bvh=prefer_bvh)
                for entity, part_id in ((first, part_a_id), (second, part_b_id)))

    precheck = indexed_only and threshold_sq is not None
    (a, count_a), (b, count_b) = roots(indexed_only and not precheck)
    surface_origins = {ref: assets[ref].get("source", {}).get("format", "source_mesh")
                       for ref in (first.get("geometry_ref"), second.get("geometry_ref")) if ref}
    basis = ("versioned_triangle_surfaces" if "angrid_native" in surface_origins.values() else "source_triangle_surfaces")
    if indexed_only:
        basis = "indexed_triangle_surfaces"
    base = {"world_version": world["version"], "geometry_basis": basis, "surface_origins": surface_origins,
            "metric": "unsigned_minimum_surface_to_surface_distance", "unit": "m",
            "entity_a_id": entity_a_id, "entity_b_id": entity_b_id, "part_a_id": part_a_id,
            "part_b_id": part_b_id, "threshold_m": threshold, "meets_threshold": None,
            "visited_pairs": 0, "triangle_pairs_tested": 0, "candidate_pairs_checked": 0,
            "distance_interval_m": [0, None], "distance_exact": False, "remaining_pairs": 0,
            "next_pair": None, "evidence": None}
    face_pairs = count_a * count_b
    if not face_pairs:
        return lambda max_cells, triangle_budget: {**base, "stop_reason": "incomplete_source_surface_coverage"}
    bound = _distance_squared(a.bounds, b.bounds)
    if precheck:
        bound = _distance_squared(_coarse_bounds(first, part_a_id, assets, a),
                                  _coarse_bounds(second, part_b_id, assets, b))
        if bound < threshold_sq:
            (a, _), (b, _) = roots(True)
            bound = _distance_squared(a.bounds, b.bounds)
    queue = Frontier()
    queue.push(bound, (a, b, 0))
    seen = set()
    visited = checked = 0
    node_limit = pair_limit = 0
    best = witness = None

    def test_faces(left, face_a, right, face_b):
        nonlocal best, witness, checked
        checked += 1
        key = (left.address["part_id"], face_a, right.address["part_id"], face_b)
        if key in seen:
            return
        seen.add(key)
        value, p, q = _triangle_pair(left.triangle(face_a), right.triangle(face_b))
        if best is None or value < best:
            best = value
            witness = {"face_a": face_a, "face_b": face_b, "part_a_id": key[0], "part_b_id": key[2],
                       "points_m": [list(map(float, p)), list(map(float, q))]}

    def search(max_cells, triangle_budget=None):
        nonlocal visited, node_limit, pair_limit, initial_faces
        node_limit += max_cells
        pair_limit += triangle_budget or 0
        if (initial_faces is not None and indexed_only and threshold_sq is not None and
                queue.lower_bound < threshold_sq and pair_limit > checked and part_a_id and part_b_id):
            test_faces(a, initial_faces[0], b, initial_faces[1])
            initial_faces = None
            base["prior_face_pair_retested"] = True
        while queue:
            bound = queue.lower_bound
            low = min(bound, best) if best is not None else bound
            if best is not None and (best <= bound or len(seen) == face_pairs):
                reason = "exact_distance"
                break
            if threshold_sq is not None and classify_threshold(low, best, threshold_sq) is not None:
                reason = "threshold_decided"
                break
            if threshold is None and epsilon is not None and best is not None:
                if Fraction(distance_interval(best)[1]) - Fraction(distance_interval(low)[0]) <= epsilon:
                    reason = "tolerance_reached"
                    break
            if visited >= node_limit:
                reason = "node_budget_reached"
                break
            bound, (left, right, offset) = queue.pop()
            visited += 1
            left_children, left_faces = left.inspect()
            right_children, right_faces = right.inspect()
            if left_children or right_children:
                if (not left_children and not left_faces) or (not right_children and not right_faces):
                    continue
                if left_children and (not right_children or _box_extent(left.bounds) >= _box_extent(right.bounds)):
                    children = ((child, right) for child in left_children)
                else:
                    children = ((left, child) for child in right_children)
                for first, second in children:
                    child_bound = _distance_squared(first.bounds, second.bounds)
                    if best is None or child_bound < best:
                        queue.push(child_bound, (first, second, 0))
                continue
            total = len(left_faces) * len(right_faces)
            while offset < total and checked < pair_limit:
                i, j = divmod(offset, len(right_faces))
                face_a, face_b = left_faces[i], right_faces[j]
                offset += 1
                test_faces(left, face_a, right, face_b)
                if best == 0 or (threshold_sq is not None and best < threshold_sq):
                    break
            if offset < total:
                queue.push(bound, (left, right, offset))
            if checked >= pair_limit and offset < total and best != 0 and (
                    threshold_sq is None or best is None or best >= threshold_sq):
                reason = "triangle_budget_reached"
                break
        else:
            reason = "exact_distance"
        low = queue.lower_bound if queue else best
        if best is not None:
            low = best if len(seen) == face_pairs else min(low, best)
        if low is None:
            raise WorldError("source surface coverage contains no reachable face pair")
        decision = classify_threshold(low, best, threshold_sq) if threshold_sq is not None else None
        if reason.endswith("budget_reached"):
            if low == best:
                reason = "exact_distance"
            elif decision is not None:
                reason = "threshold_decided"
        result = {**base, "stop_reason": reason, "visited_pairs": visited, "candidate_pairs_checked": checked,
                  "triangle_pairs_tested": len(seen), "distance_exact": low == best, "evidence": witness,
                  "source_mesh_decodes": load_mesh.cache_info().misses, "meets_threshold": decision,
                  "distance_interval_m": [distance_interval(low)[0], distance_interval(best)[1] if best is not None else None]}
        if reason.endswith("budget_reached"):
            pending = queue.peek()[1]
            result.update(remaining_pairs=len(queue), next_pair=[pending[0].address, pending[1].address])
            if _suspend:
                _suspend(search)
        return result

    return search
