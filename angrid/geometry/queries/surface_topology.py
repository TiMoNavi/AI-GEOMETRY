"""Source-boundary intersection dimension and independently evidenced solid relations."""

from functools import lru_cache

from ..spatial.primitives import _along, _box_extent, _dot, _subtract
from .geometry_relations import _entity
from .queries import DEFAULT_MAX_CELLS, MAX_CELLS
from ..spatial.oriented_box import BoxFrame
from ..assets.source_mesh import load_source_part_mesh
from ..assets.source_surfaces import source_surface
from ..spatial.triangle_contact import face_sides, normal, triangle_contact
from ..assets.volume import part_volume_status
from ...core.errors import WorldError
from ...core.world import geometry_world


def _overlap_bounds(a, b):
    return (tuple(map(max, zip(a[0], b[0]))), tuple(map(min, zip(a[1], b[1]))))


def _region_pairs(a, b, result, contacts):
    stack = [(a, b)]
    seen = set()
    while stack:
        left, right = stack.pop()
        yield "node", [left.address, right.address]
        low, high = _overlap_bounds(left.bounds, right.bounds)
        if any(x > y for x, y in zip(low, high)):
            continue
        left_children, left_faces = left.inspect()
        right_children, right_faces = right.inspect()
        if (not left_children and not left_faces) or (not right_children and not right_faces):
            continue
        if left_children or right_children:
            if left_children and (not right_children or _box_extent(left.bounds) >= _box_extent(right.bounds)):
                stack.extend((child, right) for child in left_children)
            else:
                stack.extend((left, child) for child in right_children)
            continue
        for face_a in left_faces:
            for face_b in right_faces:
                key = (left.address["part_id"], face_a, right.address["part_id"], face_b)
                yield "pair", [left.address, right.address]
                if key in seen:
                    continue
                seen.add(key)
                result["triangle_pairs_tested"] += 1
                dim, polygon, transverse = triangle_contact(left.triangle(face_a), right.triangle(face_b))
                if dim < 0:
                    continue
                pair = (key[0], key[2])
                previous = contacts.get(pair)
                if previous is None or (transverse, dim) > (previous[0], previous[1]):
                    contacts[pair] = (transverse, dim, face_a, face_b)
                witness = {"part_a_id": key[0], "face_a": face_a, "part_b_id": key[2], "face_b": face_b,
                           "points_m": [list(map(float, p)) for p in polygon]}
                if dim > result["boundary_dimension_lower_bound"]:
                    result.update(boundary_dimension_lower_bound=dim, boundary_witness=witness)
                if transverse and result["transverse_witness"] is None:
                    result["transverse_witness"] = witness


class _SolidPart:
    def __init__(self, entity, part, root, load_mesh):
        self.root = root
        self.part = part
        self.certified = part is None or part_volume_status(part) == "solid_for_closed_meshes"
        self.frame = BoxFrame(entity)
        self.mesh = lambda: load_mesh(entity["geometry_ref"], part["part_id"])
        self.count = part["triangle_count"] if part else 12
        self.address = {"entity_id": entity["id"], "part_id": part["part_id"] if part else None}
        if part:
            tree = part["octree"]
            low = tree["origin_m"]
            high = [value + tree["root_size_m"] for value in low]
            self.root_bounds = self.frame.bounds(low, high)
        else:
            self.root_bounds = root.bounds
        shells = (part or {}).get("solid_topology", {})
        self.shell_faces = None
        if part is None or shells.get("shell_count") == 1:
            self.shell_faces = [0]
        elif shells.get("shells") and len(shells["shells"]) == shells.get("shell_count"):
            self.shell_faces = [shell["shell_id"] for shell in shells["shells"]]

    def triangle(self, face):
        if self.part is None:
            return self.root.triangle(face)
        mesh = self.mesh()
        return tuple(self.frame.point(vertex) for vertex in mesh.vertices[mesh.faces[face]])

    def bounds(self):
        return self.frame.bounds(*self.mesh().bounds) if self.part is not None else self.root.bounds

    def side(self, point):
        """Parity of a regular ray. A ray through an edge is retried, never counted twice."""
        low, high = self.bounds()
        if any(p < x or p > y for p, x, y in zip(point, low, high)):
            return "outside"
        if self.part is None:
            if self.root.box is not None:
                return self.root.box.point_side(point)[0]
            return "inside" if all(x < p < y for p, x, y in zip(point, low, high)) else "surface"
        for direction in ((1, 2, 3), (2, 5, 11), (7, 13, 19)):
            hits = 0
            for i in range(self.count):
                yield "side", None
                triangle = self.triangle(i)
                n = normal(triangle)
                numerator = _dot(n, _subtract(triangle[0], point))
                denominator = _dot(n, direction)
                if numerator == 0:
                    if min(face_sides(triangle, n, point)) >= 0:
                        return "surface"
                    if denominator == 0:
                        break
                    continue
                if denominator == 0 or numerator * denominator < 0:
                    continue
                hit = _along(point, direction, numerator / denominator)
                side = min(face_sides(triangle, n, hit))
                if side == 0:
                    break
                hits += side > 0
            else:
                return "inside" if hits % 2 else "outside"
        return "undetermined"


def _support_separates(a, b, contact):
    # A shared face or vertex can lie on a sloped supporting plane, leaving
    # all three coordinate-axis bounds strictly overlapping.
    for incident, face in ((a, contact[2]), (b, contact[3])):
        tri = incident.triangle(face)
        axis = normal(tri)
        if not any(axis):
            continue
        plane_origin = tri[0]
        signs = []
        for solid in (a, b):
            negative = positive = False
            for i in range(solid.count):
                yield "side", None
                for point in solid.triangle(i):
                    value = _dot(axis, _subtract(point, plane_origin))
                    negative |= value < 0
                    positive |= value > 0
                if negative and positive:
                    break
            signs.append((negative, positive))
            if negative and positive:
                break
        if len(signs) == 2 and signs[0][::-1] == signs[1] and not all(signs[0]) and any(signs[0]):
            return {"point_m": list(map(float, plane_origin)),
                    "normal": [float(value / max(map(abs, axis))) for value in axis]}
    return None


def _within_face_halfspaces(inner, outer):
    """All inward halfspaces of one oriented closed shell form its visibility kernel."""
    low, high = inner.bounds()
    outer_low, outer_high = outer.bounds()
    if any(x < lo or y > hi for x, y, lo, hi in zip(low, high, outer_low, outer_high)):
        return False
    if outer.part is None:
        if outer.root.box is not None:
            for i in range(inner.count):
                yield "side", None
                if any(outer.root.box.point_side(p)[0] == "outside" for p in inner.triangle(i)):
                    return False
        return True
    topology = outer.part["solid_topology"]
    if topology.get("shell_count") != 1:
        return False
    if outer.part.get("native_geometry"):
        sign = 1
    else:
        shells = topology.get("shells", [])
        if len(shells) != 1 or shells[0]["orientation"] not in ("outward", "inward"):
            return False
        sign = 1 if shells[0]["orientation"] == "outward" else -1
    for i in range(outer.count):
        yield "side", None
        face = outer.triangle(i)
        axis = tuple(sign * value for value in normal(face))
        offset = _dot(axis, face[0])
        bound = sum(k * (hi if k > 0 else lo) for k, lo, hi in zip(axis, low, high))
        if bound <= offset:
            continue
        for j in range(inner.count):
            yield "side", None
            if any(_dot(axis, p) > offset for p in inner.triangle(j)):
                return False
    return True


def _classify_solids(a, b, contact, result):
    has_contact = contact is not None
    low, high = _overlap_bounds(a.root_bounds, b.root_bounds)
    if all(x < y for x, y in zip(low, high)):
        low, high = _overlap_bounds(a.bounds(), b.bounds())
    if any(x >= y for x, y in zip(low, high)):
        result.update(interiors_overlap=False, solid_relation="touching" if has_contact else "disjoint",
                      solid_reason="disjoint_open_bounds")
        return
    if has_contact and contact[0]:
        result.update(interiors_overlap=True, solid_relation="overlap", solid_reason="transverse_boundary_crossing")
        return
    if has_contact:
        within_a = yield from _within_face_halfspaces(b, a)
        within_b = yield from _within_face_halfspaces(a, b)
        if within_a or within_b:
            if within_a and within_b:
                relation = "equal"
            else:
                relation = "a_within_b" if within_b else "b_within_a"
            result.update(interiors_overlap=True, solid_relation=relation, solid_reason="closed_halfspace_containment")
            return
        candidate = tuple((x + y) / 2 for x, y in zip(low, high))
        if (yield from a.side(candidate)) == "inside" and (yield from b.side(candidate)) == "inside":
            result.update(interiors_overlap=True, solid_relation="overlap", solid_reason="shared_interior_point",
                          interior_witness_m=list(map(float, candidate)))
            return
        plane = yield from _support_separates(a, b, contact)
        if plane:
            result.update(interiors_overlap=False, solid_relation="touching", solid_reason="separating_support_plane",
                          support_plane=plane)
        else:
            result["solid_reason"] = "boundary_contact_without_interior_certificate"
        return

    # With disjoint boundaries, each connected shell lies on a single side of
    # the other solid. Test all shells in both directions, including cavity walls.
    if a.shell_faces is None or b.shell_faces is None:
        result["solid_reason"] = "incomplete_shell_list"
        return
    side_lists = []
    for solid, other in ((a, b), (b, a)):
        sides = []
        for face in solid.shell_faces:
            point = solid.triangle(face)[0]
            side = yield from other.side(point)
            if side not in ("inside", "outside"):
                result["solid_reason"] = "shell_side_undetermined"
                return
            sides.append(side)
        side_lists.append(sides)
    a_sides, b_sides = side_lists
    shared = "inside" in a_sides or "inside" in b_sides
    if not shared:
        relation = "disjoint"
    elif "outside" not in a_sides and "inside" not in b_sides:
        relation = "a_within_b"
    elif "outside" not in b_sides and "inside" not in a_sides:
        relation = "b_within_a"
    else:
        relation = "overlap"
    result.update(interiors_overlap=shared, solid_relation=relation, solid_reason="disjoint_boundaries_shell_parity",
                  shell_sides={"a_in_b": a_sides, "b_in_a": b_sides})


def _classify_targets(left, right, contacts, result):
    if not all(solid.certified for target in (left, right) for solid in target):
        result["solid_reason"] = "uncertified_solid_topology"
        return
    if len(left) == len(right) == 1:
        a, b = left[0], right[0]
        key = a.address["part_id"], b.address["part_id"]
        yield from _classify_solids(a, b, contacts.get(key), result)
        return
    # Interiors of finite regular-closed unions overlap iff some component
    # interiors overlap. One unknown pair precludes a negative verdict.
    shared = unresolved = False
    enclosed_a, enclosed_b = set(), set()
    for a in left:
        for b in right:
            yield "solid_pair", [a.address, b.address]
            key = a.address["part_id"], b.address["part_id"]
            pair = {"interiors_overlap": None, "solid_relation": "undetermined"}
            yield from _classify_solids(a, b, contacts.get(key), pair)
            unresolved |= pair["interiors_overlap"] is None
            if pair["interiors_overlap"] and not shared:
                result["solid_witness_pair"] = {"part_a_id": key[0], "part_b_id": key[1], **pair}
                shared = True
            if pair["solid_relation"] in ("a_within_b", "equal"):
                enclosed_a.add(key[0])
            if pair["solid_relation"] in ("b_within_a", "equal"):
                enclosed_b.add(key[1])
    if shared:
        relation = "overlap"
        if len(enclosed_a) == len(left) and len(enclosed_b) == len(right):
            relation = "equal"
        elif len(enclosed_a) == len(left):
            relation = "a_within_b"
        elif len(enclosed_b) == len(right):
            relation = "b_within_a"
        result.update(interiors_overlap=True, solid_relation=relation, solid_reason="component_pair_certificates")
    elif unresolved:
        result["solid_reason"] = "undetermined_component_pairs"
    else:
        result.update(interiors_overlap=False, solid_relation="touching" if contacts else "disjoint",
                      solid_reason="component_pair_certificates")


def query_surface_topology(world, entity_a_id, entity_b_id, *, part_a_id=None, part_b_id=None,
                           query_options=None, geometry_assets=None, source_loader=None, _suspend=None):
    world = geometry_world(world)
    options = {} if query_options is None else query_options
    if not isinstance(options, dict) or set(options) - {"source_policy", "max_cells", "triangle_budget"}:
        raise WorldError("source_topology accepts only max_cells and triangle_budget")
    max_cells = options.get("max_cells", DEFAULT_MAX_CELLS)
    triangles = options.get("triangle_budget", 100_000)
    for value in (max_cells, triangles):
        if type(value) is not int or not 1 <= value <= MAX_CELLS:
            raise WorldError(f"query budgets must be integers between 1 and {MAX_CELLS}")
    if entity_a_id == entity_b_id and (part_a_id is None or part_b_id is None or part_a_id == part_b_id):
        raise WorldError("the two geometry targets must be distinct")
    assets = geometry_assets or {}

    @lru_cache(maxsize=8)
    def load_mesh(ref, name):
        asset = assets[ref]
        part = next(part for part in asset["parts"] if part["part_id"] == name)
        if not part.get("native_geometry") and source_loader is None:
            raise WorldError("original geometry is required for source topology")
        return load_source_part_mesh(b"" if part.get("native_geometry") else source_loader(ref), asset, part)

    roots, solids = [], []
    for entity_id, part_id in ((entity_a_id, part_a_id), (entity_b_id, part_b_id)):
        entity = _entity(world, entity_id)
        root, _ = source_surface(world, entity, part_id, assets, load_mesh)
        roots.append(root)
        parts = [None]
        if entity.get("geometry_ref"):
            parts = [p for p in assets[entity["geometry_ref"]]["parts"] if part_id in (None, p["part_id"])]
        solids.append([_SolidPart(entity, part, root, load_mesh) for part in parts])
    result = {"world_version": world["version"], "entity_a_id": entity_a_id, "entity_b_id": entity_b_id,
              "part_a_id": part_a_id, "part_b_id": part_b_id, "geometry_basis": "versioned_triangle_surfaces",
              "boundary_semantics": "union_of_selected_part_surfaces", "boundary_relation": "undetermined",
              "boundary_complete": False, "boundary_dimension_lower_bound": -1, "boundary_witness": None,
              "transverse_witness": None, "interiors_overlap": None, "solid_relation": "undetermined",
              "solid_reason": "boundary_search_pending", "visited_pairs": 0, "candidate_pairs_checked": 0,
              "triangle_pairs_tested": 0, "solid_triangle_tests": 0, "solid_pairs_tested": 0}
    if any(root is None for root in roots):
        return {**result, "stop_reason": "incomplete_source_surface_coverage", "solid_reason": "incomplete_source_surface_coverage"}

    def work():
        contacts = {}
        yield from _region_pairs(*roots, result, contacts)
        dimension = result["boundary_dimension_lower_bound"]
        result.update(boundary_complete=True, boundary_relation={-1: "disjoint", 0: "point", 1: "line", 2: "area"}[dimension],
                      solid_reason="interior_search_pending")
        yield from _classify_targets(*solids, contacts, result)

    iterator = work()
    pending = next(iterator, None)
    def search(max_cells, triangle_budget=None):
        nonlocal pending
        triangle_budget = triangle_budget or 0
        while pending is not None:
            kind, region = pending
            if kind in ("node", "solid_pair"):
                if not max_cells:
                    break
                max_cells -= 1
                result["visited_pairs" if kind == "node" else "solid_pairs_tested"] += 1
            else:
                if not triangle_budget:
                    break
                triangle_budget -= 1
                field = "candidate_pairs_checked" if kind == "pair" else "solid_triangle_tests"
                result[field] += 1
            pending = next(iterator, None)
        if pending is None:
            return {**result, "stop_reason": "classification_complete" if result["solid_relation"] != "undetermined"
                    else result["solid_reason"], "next_pair": None}
        if _suspend:
            _suspend(search)
        return {**result, "stop_reason": "node_budget_reached" if kind in ("node", "solid_pair") else "triangle_budget_reached",
                "next_pair": region}

    return search(max_cells, triangles)
