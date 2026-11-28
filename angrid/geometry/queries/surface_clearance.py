"""Best-first minimum unsigned distance between two source surfaces."""

from fractions import Fraction
from functools import lru_cache

from ..assets.adaptive import Frontier, classify_threshold
from ..spatial.primitives import _box_extent, _distance_squared, _triangle_pair
from ..assets.source_surfaces import source_surface
from .geometry_relations import _entity
from ..assets.source_mesh import load_source_part_mesh
from .queries import DEFAULT_MAX_CELLS, MAX_CELLS, distance_interval
from ...core.errors import WorldError
from ...core.validation import finite_number
from ...core.world import geometry_world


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
                              indexed_only=False):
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

    first, second = _entity(world, entity_a_id), _entity(world, entity_b_id)
    a, count_a = source_surface(world, first, part_a_id, assets, load_mesh, indexed_only=indexed_only)
    b, count_b = source_surface(world, second, part_b_id, assets, load_mesh, indexed_only=indexed_only)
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
    queue = Frontier()
    queue.push(_distance_squared(a.bounds, b.bounds), (a, b, 0))
    seen = set()
    visited = checked = 0
    node_limit = pair_limit = 0
    best = witness = None

    def search(max_cells, triangle_budget=None):
        nonlocal visited, checked, best, witness, node_limit, pair_limit
        node_limit += max_cells
        pair_limit += triangle_budget or 0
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
                key = (left.address["part_id"], face_a, right.address["part_id"], face_b)
                offset += 1
                checked += 1
                if key in seen:
                    continue
                seen.add(key)
                value, p, q = _triangle_pair(left.triangle(face_a), right.triangle(face_b))
                if best is None or value < best:
                    best = value
                    witness = {"face_a": face_a, "face_b": face_b, "part_a_id": key[0], "part_b_id": key[2],
                               "points_m": [list(map(float, p)), list(map(float, q))]}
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
