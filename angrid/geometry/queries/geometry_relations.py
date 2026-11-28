"""Pairwise distance and contact queries over stored occupied boxes."""

from dataclasses import dataclass
from fractions import Fraction
import math

from ..assets.adaptive import Frontier, classify_threshold, octree_parts
from ..assets.cell_refinement import split_boundary_cell
from ..assets.source_mesh import load_source_part_mesh
from ..assets.voxel_assets import MAX_OCTREE_DEPTH, _coverage
from ..spatial.primitives import _box_extent, _distance_squared, _triangle_pair
from ..spatial.oriented_box import BoxFrame, OrientedBox, closest_pair, cube_bounds, oriented_cube
from .queries import MAX_CELLS, distance_interval, precision_options
from ...core.rotation import IDENTITY, is_lattice_rotation, rotate_bounds
from ..assets.volume import part_volume_status, source_volume_status
from ...core.errors import WorldError
from ...core.validation import finite_number
from ...core.world import geometry_world


@dataclass
class _Node:
    bounds: tuple
    address: dict
    expand: object = None
    box: object = None
    state: str = None
    refine: object = None
    surface_refs: tuple = None
    part_tree: object = None
    refined: bool = False


class _AdaptiveCellRefinement:
    def __init__(self, source_loader):
        self.source_loader = source_loader
        self.meshes = {}
        self.child_tests = 0
        self.triangle_tests_charged = 0
        self.triangle_tests_evaluated = 0
        self.splits = 0
        self.cell_limit = 0
        self.triangle_limit = 0
        self.stop_reason = None
        self.required_triangle_tests = None
        self.limit_reason = None
        self.triangle_pairs_tested = 0
        self.triangle_pairs_required = None
        self.surface_pairs_seen = set()

    def _part_source(self, asset, part):
        key = asset["asset_ref"], part["part_id"]
        if key in self.meshes:
            return self.meshes[key]
        if part.get("native_geometry"):
            source_bytes = b""
        elif self.source_loader is None:
            raise WorldError("adaptive cell queries require the original geometry source")
        else:
            source_bytes = self.source_loader(asset["asset_ref"])
        mesh = load_source_part_mesh(source_bytes, asset, part)
        triangles = mesh.triangles
        lower = triangles.min(axis=1)
        upper = triangles.max(axis=1)
        classifier = None
        if part_volume_status(part) == "solid_for_closed_meshes":
            from ..topology.solid_topology import SolidTopology
            topology = SolidTopology.from_mesh(mesh)
            classifier = topology.classify_clear_point
        result = triangles, lower, upper, classifier
        self.meshes[key] = result
        return result

    def bind(self, asset, part_id):
        part = next((item for item in asset["parts"] if item["part_id"] == part_id), None)
        if part is None:
            raise WorldError(f"unknown geometry part_id: {part_id}")
        return asset, part

    def closest_surface_pair(self, left, right):
        if not left.surface_refs or not right.surface_refs:
            return None, 0
        remaining = self.triangle_limit - self.triangle_tests_charged
        first_endpoint = left.part_tree.entity["id"], left.part_tree.name
        second_endpoint = right.part_tree.entity["id"], right.part_tree.name
        best = None
        for face_a in left.surface_refs:
            for face_b in right.surface_refs:
                key = (*first_endpoint, face_a, *second_endpoint, face_b)
                if key in self.surface_pairs_seen:
                    continue
                if remaining <= 0:
                    self.triangle_pairs_required = 1
                    return best, 1
                triangle_a = left.part_tree.world_triangle(face_a)
                triangle_b = right.part_tree.world_triangle(face_b)
                pair = (*_triangle_pair(triangle_a, triangle_b), face_a, face_b)
                self.surface_pairs_seen.add(key)
                self.triangle_tests_charged += 1
                self.triangle_pairs_tested += 1
                remaining -= 1
                if best is None or pair[0] < best[0]:
                    best = pair
        self.triangle_pairs_required = None
        return best, 0

    def split(self, binding, tree, parent):
        asset, part = binding
        triangles, lower, upper, classifier = self._part_source(asset, part)
        result = split_boundary_cell(
            tree, parent, triangles, lower, upper,
            classify_clear_point=classifier,
            triangle_budget=max(0, self.triangle_limit - self.triangle_tests_charged),
        )
        self.child_tests += result["child_tests"]
        self.triangle_tests_charged += result["triangle_tests_charged"]
        self.triangle_tests_evaluated += result["triangle_tests_evaluated"]
        if result["children"] is not None:
            self.splits += 1
        if result["stop_reason"] == "triangle_test_budget":
            self.stop_reason = result["stop_reason"]
            self.required_triangle_tests = result["candidate_triangle_tests_required"]
        elif result["stop_reason"] is not None:
            self.limit_reason = result["stop_reason"]
        return result


class _PartTree:
    def __init__(self, entity, name, tree, read, *, refinement=None, target_cell_size_m=None):
        self.entity = entity
        self.name = name
        self.tree = tree
        self.read = read
        self.refinement = refinement
        self.target_cell_size_m = target_cell_size_m
        self.overlay = {}
        self.cache = {}
        self._triangle_cache = {}
        self.has_occupied_leaf = False
        self.frame = BoxFrame(entity)
        # Leaf corners follow the importer's float origin + index * width.
        # Widen branch bounds when this arithmetic can round at smaller levels.
        root = Fraction(tree["root_size_m"])
        finest_depth = max(tree["max_depth"], MAX_OCTREE_DEPTH if refinement is not None else tree["max_depth"])
        finest = root / (1 << finest_depth)
        padding = []
        for origin in map(Fraction, tree["origin_m"]):
            scale = max(finest.denominator, origin.denominator)
            exact = (abs(origin) + root) * scale <= (1 << 53)
            magnitude = max(float(abs(origin) + root), float(root))
            padding.append(Fraction(0) if exact else 4 * Fraction(math.ulp(magnitude)))
        _, self.padding = rotate_bounds(self.frame.axes, tuple(-p for p in padding), padding)

    def world_bounds(self, local, width):
        return self.frame.bounds(local, tuple(Fraction(x) + Fraction(width) for x in local))

    def can_refine(self, node):
        if (self.refinement is None or self.target_cell_size_m is None
                or node.state != "boundary"):
            return False
        cell = node.address["cell"]
        depth = cell["depth"]
        size = self.tree["root_size_m"] / (1 << depth)
        return size > self.target_cell_size_m and depth < MAX_OCTREE_DEPTH

    def node(self, depth, morton, coordinate, *, default_unknown=False):
        key = depth, morton
        if key in self.cache:
            return self.cache[key]
        if default_unknown:
            if self.tree["default_leaf_state"] != "unknown":
                raise WorldError(f"{self.name}: missing stored octree node {key}")
            record = {"state": "unknown"}
        else:
            record = self.overlay.get(key)
            if record is None:
                record = self.read(depth, morton)
            if record is None:
                raise WorldError(f"{self.name}: missing stored octree node {key}")
        state = record.get("state", "branch")
        if state not in ("solid", "boundary", "branch", "unknown"):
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
                    has_stored_child = bool(mask & (1 << octant))
                    if has_stored_child or tree["default_leaf_state"] == "unknown":
                        indices = tuple(2 * n + ((octant >> axis) & 1) for axis, n in enumerate(coordinate))
                        child = self.node(depth + 1, (morton << 3) + octant, indices,
                                          default_unknown=not has_stored_child)
                        if child is not None:
                            yield child
            lower = tuple(value - pad for value, pad in zip(lower, self.padding))
            upper = tuple(value + pad for value, pad in zip(upper, self.padding))
            node = _Node((lower, upper), address, children, state="branch")
        else:
            if state in ("solid", "boundary"):
                self.has_occupied_leaf = True
            node = _Node((lower, upper), address,
                         box=None if self.frame.aligned else self.frame.cube(corner, size), state=state,
                         surface_refs=tuple(record.get("surface_refs", ())), part_tree=self)
            if state == "boundary" and self.can_refine(node):
                node.refine = lambda: self._refine(node, depth, morton, coordinate, record)
        self.cache[key] = node
        return node

    def world_triangle(self, face_id):
        if face_id not in self._triangle_cache:
            binding = self.refinement[1]
            triangles = self.refinement[0]._part_source(*binding)[0]
            triangle = tuple(
                self.frame.point(tuple(map(Fraction, vertex))) for vertex in triangles[face_id]
            )
            if len(self._triangle_cache) < 1024:
                self._triangle_cache[face_id] = triangle
            return triangle
        return self._triangle_cache[face_id]

    def _refine(self, node, depth, morton, coordinate, parent):
        if not self.can_refine(node):
            node.refine = None
            return ()
        # Indexed cell records keep their address in the lookup key.
        result = self.refinement[0].split(self.refinement[1], self.tree, {**parent, "depth": depth, "morton": morton})
        if result["children"] is None:
            if result["stop_reason"] != "triangle_test_budget":
                node.refine = None
            return None
        child_records = result["children"]
        self.overlay[depth, morton] = {"child_mask": 255}
        for child in child_records:
            self.overlay[child["depth"], child["morton"]] = child
        node.refine = None
        node.refined = True
        children = []
        for octant in range(8):
            indices = tuple(2 * n + ((octant >> axis) & 1) for axis, n in enumerate(coordinate))
            child = self.node(depth + 1, morton * 8 + octant, indices)
            if child is not None:
                children.append(child)
        children = tuple(children)
        node.state = "branch"
        node.address["cell"]["state"] = "branch"
        node.expand = lambda children=children: iter(children)
        return children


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


def _complete_source_face_index(part):
    count = part.get("indexed_surface_face_count")
    if count is None:
        nodes = part.get("octree", {}).get("nodes", ())
        count = len({face for node in nodes for face in node.get("surface_refs", ())})
    return _coverage(part, count) == "conservative_complete"


def _entity_root(world, entity, part_id, geometry_assets, *, refinement=None, target_cell_size_m=None):
    asset_ref = entity.get("geometry_ref")
    address = {"entity_id": entity["id"], "part_id": None, "cell": None}
    if not asset_ref:
        if part_id is not None:
            raise WorldError(f"{entity['id']}: part_id requires an imported geometry asset")
        size = Fraction(world["cell_size_m"])
        return _Node(cube_bounds(size, entity), address, box=oriented_cube(size, entity), state="solid"), None, []

    asset = geometry_assets.get(asset_ref)
    if asset is None:
        raise WorldError(f"missing geometry asset: {asset_ref}")
    trees = []
    for name, tree, read in octree_parts(asset, part_id):
        binding = refinement.bind(asset, name) if refinement is not None else None
        trees.append(_PartTree(
            entity, name, tree, read,
            refinement=(refinement, binding) if refinement is not None else None,
            target_cell_size_m=target_cell_size_m,
        ))
    if not trees:
        raise WorldError(f"unknown geometry part_id: {part_id}")
    counts = {p["part_id"]: p.get("indexed_occupied_leaf_count") for p in asset["parts"]}
    unknown_counts = {}
    for part in asset["parts"]:
        unknown_count = part.get("indexed_unknown_leaf_count")
        if unknown_count is None and "nodes" in part["octree"]:
            unknown_count = sum(node.get("state") == "unknown" for node in part["octree"]["nodes"])
        unknown_counts[part["part_id"]] = unknown_count
    metadata = {"voxel_size_m": min(t.tree.get("cell_size_m", t.tree["root_size_m"] / (1 << t.tree["max_depth"]))
                                    for t in trees),
                "volume_status": source_volume_status(part_volume_status(p) for p in asset["parts"]
                                                       if part_id is None or p["part_id"] == part_id)}
    roots = []
    for tree in trees:
        occupied_count = counts[tree.name]
        if (occupied_count == 0 and unknown_counts[tree.name] == 0
                and tree.tree["default_leaf_state"] == "empty"):
            continue
        tree.has_occupied_leaf = occupied_count is not None and occupied_count > 0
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
                     witness_pair=None, lower_witness_pair=None, intersection_bounds=None, visited_pairs=0,
                     trees, root_counts, oriented, pending_count=0, next_pair=None,
                     stop_reason="exact_occupancy_relation", adaptive_refinement=None,
                     distance_semantics=None, witness_source_face_ids=None):
    reads = [sum(len(tree.cache) for tree in group) for group in trees]
    occupied = [sum(node is not None and node.state in ("solid", "boundary")
                    for tree in group for node in tree.cache.values()) for group in trees]
    unknown = [sum(node is not None and node.state == "unknown"
                   for tree in group for node in tree.cache.values()) for group in trees]
    if lower_squared is None:
        interval = None
        interval_width = None
    elif upper_squared is None:
        interval = [distance_interval(lower_squared)[0], None]
        interval_width = None
    else:
        low = distance_interval(lower_squared)[0]
        high = distance_interval(upper_squared)[1]
        interval = [low, high]
        interval_width = _width(low, high)

    evidence = {
        "method": "best_first_adaptive_cells_and_source_triangles" if adaptive_refinement is not None else
                   "best_first_local_octree_pairs",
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
    if lower_witness_pair is not None:
        first, second, points = lower_witness_pair
        evidence["lower_bound_witness_a"] = first.address
        evidence["lower_bound_witness_b"] = second.address
        evidence["lower_bound_witness_points_m"] = [
            [float(value) for value in points[0]], [float(value) for value in points[1]],
        ]
    if witness_source_face_ids is not None:
        evidence["source_face_ids"] = list(witness_source_face_ids)
        if witness_pair is not None:
            first, second, _ = witness_pair
            evidence["source_faces"] = [
                {"entity_id": first.address["entity_id"], "part_id": first.address["part_id"],
                 "face_id": witness_source_face_ids[0]},
                {"entity_id": second.address["entity_id"], "part_id": second.address["part_id"],
                 "face_id": witness_source_face_ids[1]},
            ]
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
    result = {
        **threshold_fields,
        "world_version": world["version"],
        "entity_a_id": entity_a_id,
        "entity_b_id": entity_b_id,
        "part_a_id": part_a_id,
        "part_b_id": part_b_id,
        "relation": relation,
        "geometry_basis": "adaptive_source_backed_cube_cells" if adaptive_refinement is not None else
                          "stored_occupied_oriented_boxes" if oriented else "stored_occupied_axis_aligned_boxes",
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
            "budget_scope": "box_pairs_and_child_tests" if adaptive_refinement is not None else
                            "visited_box_pairs_only",
            "occupied_boxes_materialized": dict(zip(("a", "b"), occupied)),
            "unknown_boxes_materialized": dict(zip(("a", "b"), unknown)),
            "hierarchy_nodes_built": 0,
            "part_roots": dict(zip(("a", "b"), root_counts)),
            "octree_nodes_read": dict(zip(("a", "b"), reads)),
        },
        "stop_reason": stop_reason,
        "evidence": evidence,
    }
    if adaptive_refinement is not None:
        result["adaptive_refinement"] = adaptive_refinement
        result["relation_certainty"] = "certified" if relation in ("separated", "intersect") else "undetermined"
    if distance_semantics is not None:
        result["distance_semantics"] = distance_semantics
    return result


def query_entity_relation(world, entity_a_id, entity_b_id, *, part_a_id=None, part_b_id=None,
                          query_options=None, geometry_assets=None, source_loader=None, _suspend=None):
    """Measure clearance and occupancy relation between two entities or their parts."""
    if isinstance(query_options, dict) and query_options.get("source_policy") == "adaptive_cells":
        return _query_adaptive_cell_relation(
            world, entity_a_id, entity_b_id, part_a_id=part_a_id, part_b_id=part_b_id,
            query_options=query_options, geometry_assets=geometry_assets,
            source_loader=source_loader, _suspend=_suspend,
        )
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
    unknown_lower = None
    unknown_zero_possible = False
    threshold_squared = Fraction(threshold) ** 2 if threshold is not None else None
    def search(max_cells, *, triangle_budget=None):
        nonlocal visited, best, witness, unknown_lower, unknown_zero_possible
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
                unknown_pair = a.state == "unknown" or b.state == "unknown"
                if unknown_pair:
                    unknown_lower = bound if unknown_lower is None else min(unknown_lower, bound)
                    unknown_zero_possible |= bound == 0
                if overlap and not unknown_pair:
                    return _relation_result(**context, relation="intersect", lower_squared=bound,
                                            upper_squared=bound, witness_pair=(a, b, points),
                                            intersection_bounds=intersection, visited_pairs=visited)
                if not unknown_pair and (best is None or bound < best):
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
        if unknown_lower is not None:
            low = unknown_lower if low is None else min(low, unknown_lower)
        if low is None:
            relation = "undetermined" if unknown_lower is not None else "empty"
        elif unknown_zero_possible and best == 0:
            relation = "undetermined"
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


def _query_adaptive_cell_relation(world, entity_a_id, entity_b_id, *, part_a_id, part_b_id,
                                  query_options, geometry_assets, source_loader, _suspend):
    world = geometry_world(world)
    assets = geometry_assets or {}
    options = dict(query_options)
    allowed = {"source_policy", "epsilon_m", "max_cells", "threshold_m", "triangle_budget"}
    if set(options) - allowed:
        raise WorldError("adaptive_cells accepts epsilon_m, max_cells, threshold_m, and triangle_budget")
    first, second = _entity(world, entity_a_id), _entity(world, entity_b_id)
    if (entity_a_id == entity_b_id and
            (part_a_id is None or part_b_id is None or part_a_id == part_b_id)):
        raise WorldError("the two geometry targets must be distinct")

    epsilon = options.get("epsilon_m", 0.001)
    max_cells = options.get("max_cells", 2000)
    threshold = options.get("threshold_m")
    triangle_budget = options.get("triangle_budget", max_cells)
    if not finite_number(epsilon) or epsilon <= 0:
        raise WorldError("query_options.epsilon_m must be a finite positive number in metres")
    if type(max_cells) is not int or not 1 <= max_cells <= 1_000_000:
        raise WorldError("query_options.max_cells must be an integer from 1 to 1000000")
    if type(triangle_budget) is not int or not 1 <= triangle_budget <= 1_000_000:
        raise WorldError("query_options.triangle_budget must be an integer from 1 to 1000000")
    if threshold is not None and (not finite_number(threshold) or threshold < 0):
        raise WorldError("query_options.threshold_m must be non-negative and finite")

    selected = []
    selected_parts = []
    for entity, requested_part in ((first, part_a_id), (second, part_b_id)):
        asset_ref = entity.get("geometry_ref")
        if not asset_ref:
            continue
        asset = assets.get(asset_ref)
        if asset is None:
            raise WorldError(f"missing geometry asset: {asset_ref}")
        for part in asset["parts"]:
            if requested_part is None or requested_part == part["part_id"]:
                selected.append(part_volume_status(part))
                selected_parts.append(part)
    source_classification = source_volume_status(selected)
    has_voxels = bool(selected)
    complete_face_index = all(_complete_source_face_index(part) for part in selected_parts)

    if not has_voxels:
        exact_options = {key: value for key, value in options.items()
                         if key != "triangle_budget"}
        exact_options["source_policy"] = "exact_v1_cube"
        return query_entity_relation(
            world, entity_a_id, entity_b_id, part_a_id=part_a_id, part_b_id=part_b_id,
            query_options=exact_options, geometry_assets=assets, _suspend=_suspend,
        )

    if source_classification != "solid_for_closed_meshes" or not complete_face_index:
        from .surface_clearance import query_surface_clearance
        surface_options = {"source_policy": "source_surface", "epsilon_m": epsilon,
                           "max_cells": max_cells, "triangle_budget": triangle_budget}
        if threshold is not None:
            surface_options["threshold_m"] = threshold

        def decorate_surface_result(result):
            return {
                **result,
                "relation": "undetermined",
                "source_volume_classification": source_classification,
                "relation_certainty": "undetermined",
                "distance_semantics": "source_surface_distance_for_unverified_volume",
                "adaptive_fallback": {"reason": "source_volume_not_certified" if
                                      source_classification != "solid_for_closed_meshes" else
                                      "incomplete_source_face_index",
                                      "method": "source_surface_distance"},
            }

        def suspend_surface_search(resume):
            if _suspend is not None:
                _suspend(lambda more_cells, triangle_budget=None: decorate_surface_result(
                    resume(more_cells, triangle_budget=triangle_budget)))

        surface = query_surface_clearance(
            world, entity_a_id, entity_b_id, part_a_id=part_a_id, part_b_id=part_b_id,
            query_options=surface_options, geometry_assets=assets,
            source_loader=source_loader, _suspend=suspend_surface_search,
        )
        return decorate_surface_result(surface)

    refinement = _AdaptiveCellRefinement(source_loader)
    root_a, asset_a, trees_a = _entity_root(
        world, first, part_a_id, assets, refinement=refinement, target_cell_size_m=epsilon,
    )
    root_b, asset_b, trees_b = _entity_root(
        world, second, part_b_id, assets, refinement=refinement, target_cell_size_m=epsilon,
    )
    resolution = {
        "a": asset_a["voxel_size_m"] if asset_a else world["cell_size_m"],
        "b": asset_b["voxel_size_m"] if asset_b else world["cell_size_m"],
    }
    query = {"epsilon_m": float(epsilon), "max_cells": max_cells,
             "triangle_budget": triangle_budget, "source_policy": "adaptive_cells"}
    if threshold is not None:
        query["threshold_m"] = threshold
    context = dict(
        world=world, entity_a_id=entity_a_id, entity_b_id=entity_b_id,
        part_a_id=part_a_id, part_b_id=part_b_id, query_options=query,
        source_volume_classification=source_classification, resolution=resolution,
        trees=(trees_a, trees_b), root_counts=(len(trees_a), len(trees_b)),
        oriented=any(not is_lattice_rotation(entity.get("rotation_axes", IDENTITY))
                     for entity in (first, second)),
        distance_semantics="certified_bounds_for_closed_solid_sets",
    )
    if root_a is None or root_b is None:
        return _relation_result(**context, relation="empty", stop_reason="empty_geometry",
                                adaptive_refinement={"strategy": "best_first_boundary_cell_split",
                                                     "target_cell_size_m": epsilon,
                                                     "boundary_splits": 0, "child_tests_charged": 0,
                                                     "cell_test_budget": max_cells,
                                                     "triangle_tests_charged": 0,
                                                     "triangle_pairs_tested": 0,
                                                     "triangle_tests_evaluated": 0,
                                                     "triangle_test_budget": triangle_budget,
                                                     "candidate_triangle_tests_required": None,
                                                     "candidate_triangle_pairs_required": None,
                                                     "stop_reason": "empty_geometry",
                                                     "refinement_limit_reason": None})

    frontier = Frontier()
    frontier.push(_distance_squared(root_a.bounds, root_b.bounds), (root_a, root_b))
    outer_best = None
    lower_witness = None
    inner_best = None
    inner_witness = None
    witness_face_ids = None
    visited = 0
    threshold_squared = Fraction(threshold) ** 2 if threshold is not None else None

    def refinement_report(stop):
        return {
            "strategy": "best_first_boundary_cell_split",
            "target_cell_size_m": epsilon,
            "boundary_splits": refinement.splits,
            "child_tests_charged": refinement.child_tests,
            "cell_test_budget": refinement.cell_limit,
            "triangle_tests_charged": refinement.triangle_tests_charged,
            "triangle_pairs_tested": refinement.triangle_pairs_tested,
            "triangle_tests_evaluated": refinement.triangle_tests_evaluated,
            "triangle_test_budget": refinement.triangle_limit,
            "candidate_triangle_tests_required": refinement.required_triangle_tests,
            "candidate_triangle_pairs_required": refinement.triangle_pairs_required,
            "stop_reason": stop,
            "refinement_limit_reason": refinement.limit_reason,
        }

    def current_lower():
        low = frontier.lower_bound if frontier else outer_best
        if outer_best is not None:
            low = min(low, outer_best)
        if inner_best is not None and low is not None:
            low = min(low, inner_best)
        return low

    def apply_topology_result(result, topology):
        topology_relation = topology.get("solid_relation")
        mapped_relation = {
            "disjoint": "separated",
            "touching": "contact",
            "overlap": "intersect",
            "a_within_b": "intersect",
            "b_within_a": "intersect",
            "equal": "intersect",
        }.get(topology_relation)
        topology_complete = topology.get("stop_reason") == "classification_complete"
        topology_budget_limited = topology.get("stop_reason") in (
            "node_budget_reached", "triangle_budget_reached",
        )
        result["topology_fallback"] = {
            "method": "source_topology",
            "reason": "zero_cell_distance_with_unresolved_relation",
            "status": "complete" if topology_complete else
                      "budget_exhausted" if topology_budget_limited else "incomplete",
            "solid_relation": topology_relation,
            "solid_reason": topology.get("solid_reason"),
            "stop_reason": topology.get("stop_reason"),
            "next_pair": topology.get("next_pair"),
        }
        result["source_topology_evidence"] = {
            key: topology.get(key) for key in (
                "boundary_relation", "boundary_complete", "boundary_dimension_lower_bound",
                "boundary_witness", "transverse_witness", "interiors_overlap",
                "solid_reason", "solid_relation", "solid_witness_pair", "shell_sides",
                "candidate_pairs_checked", "triangle_pairs_tested", "solid_triangle_tests",
                "solid_pairs_tested",
            )
        }
        if topology_complete and mapped_relation is not None:
            result["relation"] = mapped_relation
            result["relation_certainty"] = "certified"
            result["stop_reason"] = "source_topology_classification_complete"
            if mapped_relation in ("contact", "intersect"):
                result["distance_lower_bound_m"] = 0.0
                result["distance_interval_m"] = [0.0, 0.0]
                result["distance_interval_width_m"] = 0.0
                result["met_tolerance"] = True
                if "meets_threshold" in result:
                    result["meets_threshold"] = result.get("threshold_m") == 0
        elif not topology_complete:
            result["stop_reason"] = topology.get("stop_reason")
        return result

    def start_topology(result, cell_budget, available_triangle_budget):
        if cell_budget < 1 or available_triangle_budget < 1:
            result["topology_fallback"] = {
                "method": "source_topology",
                "reason": "zero_cell_distance_with_unresolved_relation",
                "status": "waiting_for_budget",
                "remaining_cell_budget": cell_budget,
                "remaining_triangle_budget": available_triangle_budget,
            }
            if _suspend is not None:
                def resume_topology(more_cells, triangle_budget=None):
                    added_triangles = more_cells if triangle_budget is None else triangle_budget
                    next_cell_budget = min(MAX_CELLS, cell_budget + more_cells)
                    next_triangle_budget = min(MAX_CELLS, available_triangle_budget + added_triangles)
                    return start_topology(result, next_cell_budget, next_triangle_budget)
                _suspend(resume_topology)
            return result

        from .surface_topology import query_surface_topology

        def suspend_topology(resume):
            if _suspend is not None:
                def resume_topology(more_cells, triangle_budget=None):
                    added_triangles = more_cells if triangle_budget is None else triangle_budget
                    topology = resume(more_cells, triangle_budget=added_triangles)
                    return apply_topology_result(result, topology)
                _suspend(resume_topology)

        topology = query_surface_topology(
            world, entity_a_id, entity_b_id, part_a_id=part_a_id, part_b_id=part_b_id,
            query_options={"source_policy": "source_topology", "max_cells": cell_budget,
                           "triangle_budget": available_triangle_budget},
            geometry_assets=assets, source_loader=source_loader, _suspend=suspend_topology,
        )
        return apply_topology_result(result, topology)

    def finish(stop):
        low = current_lower()
        if low is None:
            relation = "empty"
        elif low > 0:
            relation = "separated"
        else:
            relation = "undetermined"
        if stop in ("node_budget_reached", "triangle_budget_reached") and _suspend is not None:
            _suspend(search)
        query["triangle_budget"] = refinement.triangle_limit
        result = _relation_result(
            **context, relation=relation, lower_squared=low, upper_squared=inner_best,
            witness_pair=inner_witness, lower_witness_pair=lower_witness,
            visited_pairs=visited, stop_reason=stop,
            pending_count=len(frontier) if stop in ("node_budget_reached", "triangle_budget_reached") else 0,
            next_pair=frontier.peek()[1] if frontier and stop in ("node_budget_reached", "triangle_budget_reached") else None,
            adaptive_refinement=refinement_report(stop),
            witness_source_face_ids=witness_face_ids,
        )
        if (relation == "undetermined" and low == 0
                and stop not in ("node_budget_reached", "triangle_budget_reached")):
            remaining_cells = max(0, refinement.cell_limit - visited - refinement.child_tests)
            remaining_triangles = max(0, refinement.triangle_limit - refinement.triangle_tests_charged)
            return start_topology(result, remaining_cells, remaining_triangles)
        return result

    def search(max_cells, *, triangle_budget=None):
        nonlocal visited, outer_best, lower_witness, inner_best, inner_witness, witness_face_ids
        refinement.cell_limit += max_cells
        cell_allowance = refinement.cell_limit
        triangle_increment = max_cells if triangle_budget is None else triangle_budget
        refinement.triangle_limit += triangle_increment
        refinement.stop_reason = None
        query["max_cells"] = cell_allowance
        query["triangle_budget"] = refinement.triangle_limit
        while frontier:
            bound, (a, b) = frontier.peek()
            low = current_lower()
            low = bound if low is None else min(bound, low)
            if inner_best is not None and low == inner_best:
                stop = "exact_distance"
                break
            if threshold_squared is not None:
                nonempty = all(not group or any(tree.has_occupied_leaf for tree in group)
                               for group in (trees_a, trees_b))
                if nonempty and classify_threshold(low, inner_best, threshold_squared) is not None:
                    stop = "threshold_decided"
                    break
            elif inner_best is not None and _width(distance_interval(low)[0], distance_interval(inner_best)[1]) <= epsilon:
                stop = "tolerance_reached"
                break
            if visited + refinement.child_tests >= cell_allowance:
                stop = "node_budget_reached"
                break

            bound, (a, b) = frontier.pop()
            visited += 1

            if a.expand is not None or b.expand is not None:
                if a.expand is not None and (b.expand is None or _box_extent(a.bounds) >= _box_extent(b.bounds)):
                    pairs = ((child, b) for child in a.expand())
                else:
                    pairs = ((a, child) for child in b.expand())
                for pair in pairs:
                    lower = _distance_squared(pair[0].bounds, pair[1].bounds)
                    if inner_best is None or lower <= inner_best:
                        frontier.push(lower, pair)
                continue

            surface_pair, required_pairs = refinement.closest_surface_pair(a, b)
            if surface_pair is not None:
                value, point_a, point_b, face_a, face_b = surface_pair
                if inner_best is None or value < inner_best:
                    inner_best = value
                    inner_witness = (a, b, (point_a, point_b))
                    witness_face_ids = (face_a, face_b)

            refinable = []
            for node in (a, b):
                if node.refine is not None and not node.part_tree.can_refine(node):
                    node.refine = None
                if node.refine is not None:
                    refinable.append(node)
            exact_pair_bound = None
            if a.box is not None or b.box is not None:
                box_a = a.box or OrientedBox.from_bounds(a.bounds)
                box_b = b.box or OrientedBox.from_bounds(b.bounds)
                exact_pair_bound = closest_pair(box_a, box_b)[0]
            else:
                exact_pair_bound = _distance_squared(a.bounds, b.bounds)
            if refinable and exact_pair_bound != inner_best:
                target = max(refinable, key=lambda node: _box_extent(node.bounds))
                other = b if target is a else a
                if visited + refinement.child_tests + 8 > cell_allowance:
                    frontier.push(bound, (a, b))
                    stop = "node_budget_reached"
                    break
                children = target.refine()
                if refinement.stop_reason == "triangle_test_budget":
                    frontier.push(bound, (a, b))
                    stop = "triangle_budget_reached"
                    break
                if children:
                    for child in children:
                        pair = (child, other) if target is a else (other, child)
                        lower = _distance_squared(pair[0].bounds, pair[1].bounds)
                        if inner_best is None or lower <= inner_best:
                            frontier.push(lower, pair)
                    continue
                if target.refined:
                    continue
                if target.refine is not None:
                    frontier.push(bound, (a, b))
                    stop = "triangle_budget_reached"
                    break

            if required_pairs and not refinable:
                frontier.push(bound, (a, b))
                stop = "triangle_budget_reached"
                break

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

            if outer_best is None or bound < outer_best:
                outer_best = bound
                lower_witness = (a, b, points)

            if a.state == "solid" and b.state == "solid":
                if overlap:
                    return _relation_result(
                        **context, relation="intersect", lower_squared=Fraction(0),
                        upper_squared=Fraction(0), witness_pair=(a, b, points),
                        lower_witness_pair=(a, b, points), intersection_bounds=intersection,
                        visited_pairs=visited, stop_reason="certified_solid_cell_overlap",
                        adaptive_refinement=refinement_report("certified_solid_cell_overlap"),
                        witness_source_face_ids=None,
                    )
                if inner_best is None or bound < inner_best:
                    inner_best, inner_witness = bound, (a, b, points)
                    witness_face_ids = None
        else:
            low = current_lower()
            if (low is not None and inner_best is not None
                    and _width(distance_interval(low)[0], distance_interval(inner_best)[1]) > epsilon):
                stop = refinement.limit_reason or "target_cell_size_reached"
            else:
                stop = "frontier_exhausted"
        return finish(stop)

    return search(max_cells, triangle_budget=triangle_budget)
