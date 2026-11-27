"""Pairwise distance and contact queries over stored occupied boxes."""

from dataclasses import dataclass
from fractions import Fraction
import math

from .adaptive import Frontier, classify_threshold, octree_parts
from .oriented_box import BoxFrame, OrientedBox, closest_pair
from .queries import cube_bounds, distance_interval, oriented_cube, precision_options
from .rotation import IDENTITY, is_lattice_rotation, rotate_bounds
from .volume import part_volume_status, source_volume_status
from .world import WorldError, finite_number, geometry_world


@dataclass
class _Node:
    bounds: tuple
    address: dict
    expand: object = None
    box: object = None


class _PartTree:
    def __init__(self, entity, name, tree, read):
        self.entity = entity
        self.name = name
        self.tree = tree
        self.read = read
        self.cache = {}
        self.has_occupied_leaf = False
        self.frame = BoxFrame(entity)
        # Leaf corners follow the importer's float origin + index * width.
        # Widen branch bounds when this arithmetic can round at smaller levels.
        root = Fraction(tree["root_size_m"])
        finest = root / (1 << tree["max_depth"])
        padding = []
        for origin in map(Fraction, tree["origin_m"]):
            scale = max(finest.denominator, origin.denominator)
            exact = (abs(origin) + root) * scale <= (1 << 53)
            magnitude = max(float(abs(origin) + root), float(root))
            padding.append(Fraction(0) if exact else 4 * Fraction(math.ulp(magnitude)))
        _, self.padding = rotate_bounds(self.frame.axes, tuple(-p for p in padding), padding)

    def world_bounds(self, local, width):
        return self.frame.bounds(local, tuple(Fraction(x) + Fraction(width) for x in local))

    def node(self, depth, morton, coordinate):
        key = depth, morton
        if key in self.cache:
            return self.cache[key]
        record = self.read(depth, morton)
        if record is None:
            raise WorldError(f"{self.name}: missing stored octree node {key}")
        state = record.get("state", "branch")
        if state not in ("solid", "boundary", "branch"):
            self.cache[key] = None
            return None
        tree = self.tree
        size = tree["root_size_m"] / (1 << depth)
        corner = [origin + index * size for origin, index in zip(tree["origin_m"], coordinate)]
        lower, upper = self.world_bounds(corner, size)
        address = {"entity_id": self.entity["id"], "part_id": self.name, "cell": {
            "part_id": self.name, "state": state, "depth": depth, "morton": morton,
            "corner_m": [float(value) for value in lower], "cell_size_m": size}}
        if not self.frame.aligned:
            address["cell"].update(corner_m=list(map(float, self.frame.point(corner))),
                                   rotation_axes=self.entity["rotation_axes"])
        if state == "branch":
            mask = record["child_mask"]
            def children():
                for octant in range(8):
                    if mask & (1 << octant):
                        indices = tuple(2 * n + ((octant >> axis) & 1) for axis, n in enumerate(coordinate))
                        child = self.node(depth + 1, (morton << 3) + octant, indices)
                        if child is not None:
                            yield child
            lower = tuple(value - pad for value, pad in zip(lower, self.padding))
            upper = tuple(value + pad for value, pad in zip(upper, self.padding))
            node = _Node((lower, upper), address, children)
        else:
            self.has_occupied_leaf = True
            node = _Node((lower, upper), address, box=None if self.frame.aligned else self.frame.cube(corner, size))
        self.cache[key] = node
        return node


def _distance_squared(first, second):
    offsets = tuple(max(Fraction(0), a_low - b_high, b_low - a_high)
                    for a_low, a_high, b_low, b_high in zip(
                        first[0], first[1], second[0], second[1]))
    return sum(offset * offset for offset in offsets)


def _intersection(first, second):
    lower = tuple(max(a, b) for a, b in zip(first[0], second[0]))
    upper = tuple(min(a, b) for a, b in zip(first[1], second[1]))
    if any(low > high for low, high in zip(lower, upper)):
        return None
    return lower, upper, all(low < high for low, high in zip(lower, upper))


def _witness_points(first, second):
    point_a, point_b = [], []
    for a_low, a_high, b_low, b_high in zip(
            first[0], first[1], second[0], second[1]):
        if a_high < b_low:
            point_a.append(a_high)
            point_b.append(b_low)
        elif b_high < a_low:
            point_a.append(a_low)
            point_b.append(b_high)
        else:
            shared = max(a_low, b_low) * Fraction(1, 2) + min(a_high, b_high) * Fraction(1, 2)
            point_a.append(shared)
            point_b.append(shared)
    return point_a, point_b


def _width(lower, upper):
    exact = Fraction(upper) - Fraction(lower)
    width = upper - lower
    return math.nextafter(width, math.inf) if Fraction(width) < exact else width


def _entity(world, entity_id):
    if not isinstance(entity_id, str) or not entity_id.strip():
        raise WorldError("entity IDs must be non-empty strings")
    entity = next((item for item in world["entities"] if item["id"] == entity_id), None)
    if entity is None:
        raise WorldError(f"unknown entity ID: {entity_id}")
    return entity


def _entity_root(world, entity, part_id, geometry_assets):
    asset_ref = entity.get("geometry_ref")
    address = {"entity_id": entity["id"], "part_id": None, "cell": None}
    if not asset_ref:
        if part_id is not None:
            raise WorldError(f"{entity['id']}: part_id requires an imported geometry asset")
        size = Fraction(world["cell_size_m"])
        return _Node(cube_bounds(size, entity), address, box=oriented_cube(size, entity)), None, []

    asset = geometry_assets.get(asset_ref)
    if asset is None:
        raise WorldError(f"missing geometry asset: {asset_ref}")
    trees = [_PartTree(entity, name, tree, read) for name, tree, read in octree_parts(asset, part_id)]
    if not trees:
        raise WorldError(f"unknown geometry part_id: {part_id}")
    counts = {p["part_id"]: p.get("indexed_occupied_leaf_count") for p in asset["parts"]}
    metadata = {"voxel_size_m": min(t.tree.get("cell_size_m", t.tree["root_size_m"] / (1 << t.tree["max_depth"]))
                                    for t in trees),
                "volume_status": source_volume_status(part_volume_status(p) for p in asset["parts"]
                                                       if part_id is None or p["part_id"] == part_id)}
    roots = []
    for tree in trees:
        occupied_count = counts[tree.name]
        if occupied_count == 0:
            continue
        tree.has_occupied_leaf = occupied_count is not None
        if len(trees) == 1:
            root = tree.node(0, 0, (0, 0, 0))
        else:
            # Multi-part models can have thousands of roots. Read their headers
            # here, and defer node I/O until a candidate actually needs that part.
            size = Fraction(tree.tree["root_size_m"])
            low, high = tree.world_bounds(tree.tree["origin_m"], size)
            bounds = (tuple(x - pad for x, pad in zip(low, tree.padding)),
                      tuple(x + pad for x, pad in zip(high, tree.padding)))

            def expand_part(tree=tree):
                node = tree.node(0, 0, (0, 0, 0))
                return (node,) if node is not None else ()

            root = _Node(bounds, {**address, "part_id": tree.name}, expand_part)
        if root is not None:
            roots.append(root)
    if not roots:
        return None, metadata, trees
    def group(start, end):
        if end - start == 1:
            return roots[start]
        lo = tuple(min(roots[i].bounds[0][a] for i in range(start, end)) for a in range(3))
        hi = tuple(max(roots[i].bounds[1][a] for i in range(start, end)) for a in range(3))
        mid = (start + end) // 2
        return _Node((lo, hi), address, lambda: (group(start, mid), group(mid, end)))

    return group(0, len(roots)), metadata, trees


def _relation_result(*, world, entity_a_id, entity_b_id, part_a_id, part_b_id,
                     query_options, source_volume_classification,
                     resolution, relation, lower_squared=None, upper_squared=None,
                     witness_pair=None, intersection_bounds=None, visited_pairs=0,
                     trees, root_counts, oriented, pending_count=0, next_pair=None, stop_reason="exact_occupancy_relation"):
    reads = [sum(len(tree.cache) for tree in group) for group in trees]
    occupied = [sum(node is not None and node.expand is None for tree in group for node in tree.cache.values())
                for group in trees]
    if upper_squared is None:
        interval = None
        interval_width = None
    else:
        low = distance_interval(lower_squared)[0]
        high = distance_interval(upper_squared)[1]
        interval = [low, high]
        interval_width = _width(low, high)

    evidence = {
        "method": "best_first_local_octree_pairs",
        "witness_a": None,
        "witness_b": None,
        "witness_points_m": None,
    }
    if witness_pair is not None:
        first, second, points = witness_pair
        point_a, point_b = points
        evidence.update(
            witness_a=first.address,
            witness_b=second.address,
            witness_points_m=[[float(value) for value in point_a],
                              [float(value) for value in point_b]],
        )
    if intersection_bounds is not None:
        evidence["intersection_bounds_m"] = [
            [float(value) for value in intersection_bounds[0]],
            [float(value) for value in intersection_bounds[1]],
        ]

    threshold = query_options.get("threshold_m")
    threshold_fields = {}
    if threshold is not None:
        nonempty = all(not group or any(tree.has_occupied_leaf for tree in group) for group in trees)
        verdict = None
        if nonempty and lower_squared is not None:
            verdict = classify_threshold(lower_squared, upper_squared, Fraction(threshold) ** 2)
        threshold_fields = {"threshold_m": threshold, "predicate": "distance_at_least_threshold_inclusive",
                            "meets_threshold": verdict}
    return {
        **threshold_fields,
        "world_version": world["version"],
        "entity_a_id": entity_a_id,
        "entity_b_id": entity_b_id,
        "part_a_id": part_a_id,
        "part_b_id": part_b_id,
        "relation": relation,
        "geometry_basis": "stored_occupied_oriented_boxes" if oriented else "stored_occupied_axis_aligned_boxes",
        "unit": "m",
        "distance_lower_bound_m": distance_interval(lower_squared)[0] if lower_squared is not None else None,
        "distance_interval_m": interval,
        "distance_interval_width_m": interval_width,
        "met_tolerance": interval_width is not None and interval_width <= query_options["epsilon_m"],
        "source_volume_classification": source_volume_classification,
        "target_resolution_m": resolution,
        "query_options": query_options,
        "visited_pairs": visited_pairs,
        "candidate_box_counts": dict(zip(("a", "b"), occupied)),
        "remaining_pairs": pending_count,
        "next_pair": [node.address for node in next_pair] if next_pair else None,
        "preprocessing": {
            "budget_scope": "visited_box_pairs_only",
            "occupied_boxes_materialized": dict(zip(("a", "b"), occupied)),
            "hierarchy_nodes_built": 0,
            "part_roots": dict(zip(("a", "b"), root_counts)),
            "octree_nodes_read": dict(zip(("a", "b"), reads)),
        },
        "stop_reason": stop_reason,
        "evidence": evidence,
    }


def query_entity_relation(world, entity_a_id, entity_b_id, *, part_a_id=None, part_b_id=None,
                          query_options=None, geometry_assets=None, _suspend=None):
    """Measure clearance and occupancy relation between two entities or their parts."""
    world = geometry_world(world)
    geometry_assets = geometry_assets or {}
    entity_a = _entity(world, entity_a_id)
    entity_b = _entity(world, entity_b_id)
    if (entity_a_id == entity_b_id and
            (part_a_id is None or part_b_id is None or part_a_id == part_b_id)):
        raise WorldError("the two geometry targets must be distinct")

    root_a, asset_a, trees_a = _entity_root(world, entity_a, part_a_id, geometry_assets)
    root_b, asset_b, trees_b = _entity_root(world, entity_b, part_b_id, geometry_assets)
    has_voxels = asset_a is not None or asset_b is not None
    threshold = None
    if isinstance(query_options, dict) and "threshold_m" in query_options:
        query_options = query_options.copy()
        threshold = query_options.pop("threshold_m")
        if not finite_number(threshold) or threshold < 0:
            raise WorldError("query_options.threshold_m must be non-negative and finite")
    epsilon, budget, source_policy = precision_options(query_options, has_voxels=has_voxels)
    query = {"epsilon_m": epsilon, "max_cells": budget, "source_policy": source_policy}
    if threshold is not None:
        query["threshold_m"] = threshold
    source_classification = source_volume_status(
        asset["volume_status"] for asset in (asset_a, asset_b) if asset is not None)
    resolution = {
        "a": asset_a["voxel_size_m"] if asset_a else world["cell_size_m"],
        "b": asset_b["voxel_size_m"] if asset_b else world["cell_size_m"],
    }

    context = dict(world=world, entity_a_id=entity_a_id, entity_b_id=entity_b_id, part_a_id=part_a_id,
                   part_b_id=part_b_id, query_options=query, source_volume_classification=source_classification,
                   resolution=resolution, trees=(trees_a, trees_b), root_counts=(len(trees_a), len(trees_b)),
                   oriented=any(not is_lattice_rotation(e.get("rotation_axes", IDENTITY)) for e in (entity_a, entity_b)))
    if root_a is None or root_b is None:
        return _relation_result(**context, relation="empty", stop_reason="empty_geometry")

    frontier = Frontier()
    frontier.push(_distance_squared(root_a.bounds, root_b.bounds), (root_a, root_b))
    best = None
    witness = None
    visited = 0
    threshold_squared = Fraction(threshold) ** 2 if threshold is not None else None
    def search(max_cells, *, triangle_budget=None):
        nonlocal visited, best, witness
        allowance = visited + max_cells
        context["query_options"] = {**query, "max_cells": allowance}
        while frontier:
            bound = frontier.lower_bound
            low = min(bound, best) if best is not None else bound
            if best is not None and (bound > best or bound == best > 0):
                stop = "exact_occupancy_relation" if best == 0 else "exact_distance"
                break
            if threshold_squared is not None:
                nonempty = all(not group or any(tree.has_occupied_leaf for tree in group)
                               for group in (trees_a, trees_b))
                if nonempty and classify_threshold(low, best, threshold_squared) is not None:
                    stop = "threshold_decided"
                    break
            elif best is not None and low > 0:
                if _width(distance_interval(low)[0], distance_interval(best)[1]) <= epsilon:
                    stop = "tolerance_reached"
                    break
            if visited >= allowance:
                stop = "node_budget_reached"
                break

            bound, (a, b) = frontier.pop()
            visited += 1
            if a.expand is None and b.expand is None:
                intersection = None
                if a.box is not None or b.box is not None:
                    box_a = a.box or OrientedBox.from_bounds(a.bounds)
                    box_b = b.box or OrientedBox.from_bounds(b.bounds)
                    bound, point_a, point_b = closest_pair(box_a, box_b)
                    points = point_a, point_b
                    overlap = bound == 0 and box_a.interiors_overlap(box_b)
                else:
                    points = _witness_points(a.bounds, b.bounds)
                    intersection = _intersection(a.bounds, b.bounds)
                    overlap = intersection is not None and intersection[2]
                if overlap:
                    return _relation_result(**context, relation="intersect", lower_squared=bound,
                                            upper_squared=bound, witness_pair=(a, b, points),
                                            intersection_bounds=intersection, visited_pairs=visited)
                if best is None or bound < best:
                    best, witness = bound, (a, b, points)
                continue

            if a.expand is not None and (b.expand is None or _box_extent(a.bounds) >= _box_extent(b.bounds)):
                pairs = ((child, b) for child in a.expand())
            else:
                pairs = ((a, child) for child in b.expand())
            for pair in pairs:
                lower = _distance_squared(pair[0].bounds, pair[1].bounds)
                if best is None or lower <= best:
                    frontier.push(lower, pair)
        else:
            stop = "empty_geometry" if best is None else "exact_occupancy_relation" if best == 0 else "exact_distance"

        low = frontier.lower_bound if frontier else best
        if best is not None:
            low = min(low, best)
        if low is None:
            relation = "empty"
        elif best == 0 and (not frontier or frontier.lower_bound > 0):
            relation = "contact"
        elif low > 0 and (best is not None or stop == "threshold_decided"):
            relation = "separated"
        else:
            relation = "undetermined"
        if stop == "node_budget_reached" and _suspend is not None:
            _suspend(search)
        return _relation_result(**context, relation=relation, lower_squared=low, upper_squared=best,
                                witness_pair=witness, visited_pairs=visited, stop_reason=stop,
                                pending_count=len(frontier) if stop == "node_budget_reached" else 0,
                                next_pair=frontier.peek()[1] if stop == "node_budget_reached" else None)

    return search(budget)


def _box_extent(bounds):
    return max(bounds[1][axis] - bounds[0][axis] for axis in range(3))
