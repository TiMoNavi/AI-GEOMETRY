"""Best-first minimum unsigned distance between two source surfaces."""

from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache

from .adaptive import Frontier, IndexedAsset, classify_threshold, octree_parts
from .geometry_point import _closest_triangle, _coverage, _dot, _subtract
from .geometry_relations import _box_extent, _distance_squared, _entity
from .oriented_box import BoxFrame
from .source_mesh import load_source_part_mesh
from .voxel_assets import _cell_bounds, validate_voxel_asset
from .queries import DEFAULT_MAX_CELLS, MAX_CELLS, cube_bounds, distance_interval, oriented_cube
from .world import WorldError, finite_number, geometry_world


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0])


def _along(origin, direction, t):
    return tuple(x + y * t for x, y in zip(origin, direction))


def _edges(triangle):
    return zip(triangle, triangle[1:] + triangle[:1])


def _pierce(a, b, triangle):
    normal = _cross(_subtract(triangle[1], triangle[0]), _subtract(triangle[2], triangle[0]))
    direction = _subtract(b, a)
    denom = _dot(normal, direction)
    if denom:
        t = _dot(normal, _subtract(triangle[0], a)) / denom
        if 0 <= t <= 1:
            p = _along(a, direction, t)
            if all(_dot(normal, _cross(_subtract(y, x), _subtract(p, x))) >= 0
                   for x, y in _edges(triangle)):
                return p
    return None


def _triangle_pair(first, second):
    """Return exact squared distance and closest points for reconstructed binary coordinates."""
    for triangle, other in ((first, second), (second, first)):
        for a, b in _edges(triangle):
            p = _pierce(a, b, other)
            if p is not None:
                return Fraction(0), p, p
    candidates = []
    for p in first:
        squared, q = _closest_triangle(p, second)
        candidates.append((squared, p, q))
    for q in second:
        squared, p = _closest_triangle(q, first)
        candidates.append((squared, p, q))
    # Endpoints against faces cover edge endpoints, parallel segments and collapsed
    # triangles. Only interior closest points of two nonparallel edges remain.
    for a, b in _edges(first):
        u = _subtract(b, a)
        uu = _dot(u, u)
        for c, d in _edges(second):
            v, w = _subtract(d, c), _subtract(a, c)
            vv, uv = _dot(v, v), _dot(u, v)
            det = uu * vv - uv * uv
            if det:
                uw, vw = _dot(u, w), _dot(v, w)
                s, t = (uv * vw - vv * uw) / det, (uu * vw - uv * uw) / det
                if 0 <= s <= 1 and 0 <= t <= 1:
                    p, q = _along(a, u, s), _along(c, v, t)
                    delta = _subtract(p, q)
                    candidates.append((_dot(delta, delta), p, q))
    return min(candidates)


@dataclass
class _Region:
    bounds: tuple
    address: dict
    inspect: object  # returns (children, source face IDs)
    triangle: object = None
    box: object = None


def _cube_surface(world, entity):
    size = Fraction(world["cell_size_m"])
    bounds = cube_bounds(size, entity)
    frame = BoxFrame(entity)
    faces = []
    for axis in range(3):
        for side in (0, 1):
            corners = []
            for u, v in ((0, 0), (1, 0), (1, 1), (0, 1)):
                bits = [0, 0, 0]
                bits[axis], bits[(axis + 1) % 3], bits[(axis + 2) % 3] = side, u, v
                local = tuple((cell + bit) * size for cell, bit in zip(entity["local_cell"], bits))
                corners.append(frame.point(local))
            faces.extend([(corners[0], corners[1], corners[2]), (corners[0], corners[2], corners[3])])
    return _Region(bounds, {"entity_id": entity["id"], "part_id": None},
                   lambda: ((), range(12)), faces.__getitem__, oriented_cube(size, entity))


def _part_root(entity, part, tree, read, load_mesh):
    frame = BoxFrame(entity)

    @lru_cache(maxsize=512)
    def triangle(index):
        mesh = load_mesh()
        return tuple(frame.point(vertex) for vertex in mesh.vertices[mesh.faces[index]])

    @lru_cache(maxsize=4096)
    def inspect(depth, morton):
        record = read(depth, morton)
        if record is None:
            raise WorldError("surface query encountered a missing indexed child")
        if "child_mask" in record:
            return tuple(node(depth + 1, morton * 8 + i)
                         for i in range(8) if record["child_mask"] & (1 << i)), ()
        return (), record.get("surface_refs", ())

    def node(depth, morton):
        bounds = frame.bounds(*_cell_bounds(tree, depth, morton))
        address = {"entity_id": entity["id"], "part_id": part["part_id"], "depth": depth, "morton": morton}
        return _Region(bounds, address, lambda: inspect(depth, morton), triangle)

    return node(0, 0)


def _group(parts, entity_id):
    if len(parts) == 1:
        return parts[0]
    bounds = tuple(tuple(func(p.bounds[end][axis] for p in parts) for axis in range(3))
                   for end, func in enumerate((min, max)))
    @lru_cache(maxsize=1)
    def children():
        middle = len(parts) // 2
        return (_group(parts[:middle], entity_id), _group(parts[middle:], entity_id)), ()
    return _Region(bounds, {"entity_id": entity_id, "part_id": None}, children)


def _surface(world, entity, part_id, assets, load_mesh):
    ref = entity.get("geometry_ref")
    if not ref:
        if part_id is not None:
            raise WorldError("part_id requires an imported geometry asset")
        return _cube_surface(world, entity), 12
    asset = assets.get(ref)
    if asset is None:
        raise WorldError(f"missing geometry asset: {ref}")
    if not isinstance(asset, IndexedAsset):
        validate_voxel_asset(asset)
    part_by_name = {part["part_id"]: part for part in asset["parts"]}
    roots = []
    face_count = 0
    for name, tree, read in octree_parts(asset, part_id):
        part = part_by_name[name]
        count = part.get("indexed_surface_face_count") if isinstance(asset, IndexedAsset) else None
        if count is None:
            count = len({f for n in tree["nodes"] for f in n.get("surface_refs", ())})
        if _coverage(part, count) != "conservative_complete":
            return None, 0
        face_count += count
        roots.append(_part_root(entity, part, tree, read, lambda name=name: load_mesh(ref, name)))
    if not roots:
        raise WorldError(f"unknown geometry part_id: {part_id}")
    return _group(roots, entity["id"]), face_count


def query_surface_clearance(world, entity_a_id, entity_b_id, *, part_a_id=None, part_b_id=None,
                            query_options=None, geometry_assets=None, source_loader=None, _suspend=None):
    """Search source boundary triangles, including boundaries of enclosed objects."""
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
    a, count_a = _surface(world, first, part_a_id, assets, load_mesh)
    b, count_b = _surface(world, second, part_b_id, assets, load_mesh)
    surface_origins = {ref: assets[ref].get("source", {}).get("format", "source_mesh")
                       for ref in (first.get("geometry_ref"), second.get("geometry_ref")) if ref}
    basis = ("versioned_triangle_surfaces" if "angrid_native" in surface_origins.values() else "source_triangle_surfaces")
    base = {"world_version": world["version"], "geometry_basis": basis, "surface_origins": surface_origins,
            "metric": "unsigned_minimum_surface_to_surface_distance", "unit": "m",
            "entity_a_id": entity_a_id, "entity_b_id": entity_b_id, "part_a_id": part_a_id,
            "part_b_id": part_b_id, "threshold_m": threshold, "meets_threshold": None,
            "visited_pairs": 0, "triangle_pairs_tested": 0, "candidate_pairs_checked": 0,
            "distance_interval_m": [0, None], "distance_exact": False, "remaining_pairs": 0,
            "next_pair": None, "evidence": None}
    face_pairs = count_a * count_b
    if not face_pairs:
        return {**base, "stop_reason": "incomplete_source_surface_coverage"}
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

    return search(max_cells, default_triangles)
