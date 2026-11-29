"""World-space material intersection, directed differences and contact dimension."""

from fractions import Fraction
from heapq import heappush, heapreplace
from itertools import product
import math
from typing import NamedTuple

from ...core.errors import WorldError
from ..spatial.cell_cover import CellCover
from ..spatial.oriented_box import BoxFrame
from ..spatial.primitives import _along, _cross, _dot, _subtract
from ..spatial.triangle_contact import _clip
from .queries import _float_enclosure, distance_interval


# Each pair of disjoint covers contributes four intersection measures:
# I_a ∩ I_b, I_a ∩ O_b, O_a ∩ I_b, O_a ∩ O_b, in that order.
_ZERO = (0, 0, 0, 0)
_STATUS = {-1: "separated", 0: "point_contact", 1: "edge_contact", 2: "face_contact",
           3: "positive_volume_overlap"}


class _Intersection(NamedTuple):
    volume: Fraction
    dimension: int
    point: tuple
    area_squared: Fraction = 0


_DISJOINT = _Intersection(0, -1, ())


def _bounds_intersection(a, b):
    low = tuple(map(max, zip(a[0], b[0])))
    high = tuple(map(min, zip(a[1], b[1])))
    widths = [y - x for x, y in zip(low, high)]
    if min(widths) < 0:
        return _DISJOINT
    dim = sum(w > 0 for w in widths)
    area = math.prod(w for w in widths if w > 0) if dim == 2 else 0
    return _Intersection(math.prod(widths), dim, tuple((x + y) / 2 for x, y in zip(low, high)), area * area)


def _box_faces(box):
    """Six closed face polygons and their inward halfspace planes."""
    faces = []
    for i, n in enumerate(box.normals):
        u, v = (box.edges[j] for j in range(3) if j != i)
        for side in (0, 1):
            origin = _along(box.origin, box.edges[i], side)
            p = _along(origin, u, 1)
            poly = [origin, p, _along(p, v, 1), _along(origin, v, 1)]
            normal = tuple(-x for x in n) if side else n
            faces.append((poly, normal, _dot(normal, origin)))
    return faces


def _oriented_intersection(a, b):
    """Clip the twelve convex faces, retaining zero-volume tangencies exactly.

    Facets of an intersection are subsets of the input facets. Their cones to
    an interior point tile the volume; coplanar input faces give one facet.
    """
    first, second = _box_faces(a), _box_faces(b)
    points = set()
    facets = {}
    for subject, clipper in ((first, second), (second, first)):
        for poly, normal, offset in subject:
            for _, n, d in clipper:
                heights = [_dot(n, point) - d for point in poly]
                if min(heights) < 0:
                    poly = _clip(poly, heights)
                    if not poly:
                        break
            points.update(poly)
            if len(poly) >= 3:
                factor = next(x for x in normal if x)
                key = tuple(x / factor for x in (*normal, offset))
                if key not in facets:
                    facets[key] = poly
    if not points:
        return _DISJOINT
    center = tuple(sum(coords) / len(points) for coords in zip(*points))
    six_volume = area_squared = Fraction(0)
    for poly in facets.values():
        base = poly[0]
        vectors = [_cross(_subtract(p, base), _subtract(q, base)) for p, q in zip(poly[1:], poly[2:])]
        area_vector = tuple(map(sum, zip(*vectors)))
        six_volume += abs(_dot(_subtract(base, center), area_vector))
        area_squared = max(area_squared, _dot(area_vector, area_vector) / 4)
    dimension = 3 if six_volume else 2 if area_squared else int(len(points) > 1)
    return _Intersection(six_volume / 6, dimension, center, area_squared if dimension == 2 else 0)


def _subtree_volumes(cover):
    """Inner and outer volumes in the stored world pose, including its exact determinant."""
    edges = cover.frame.cube((0, 0, 0), cover.width).edges
    root_volume = abs(_dot(edges[0], _cross(edges[1], edges[2])))
    volumes = {}

    def visit(node):
        if node.children:
            totals = tuple(map(sum, zip(*(visit(child) for child in node.children))))
        else:
            outer = root_volume / (1 << (3 * node.depth))
            totals = (outer if node.solid is node else 0, outer)
        volumes[node] = totals
        return totals

    if cover.root:
        visit(cover.root)
    return volumes


def _address(node):
    return {"depth": node.depth, "morton": node.morton}


def _interval(low, high):
    return [_float_enclosure(low)[0], _float_enclosure(high)[1]]


def disjoint_material_volume(tree, counts, pose):
    """The difference from a disjoint part is this part's entire material cover."""
    width = Fraction(tree["root_size_m"]) / (1 << tree["max_depth"])
    edges = BoxFrame({"rotation_axes": pose[0], "translation_m": pose[1]}).cube((0, 0, 0), width).edges
    cell_volume = abs(_dot(edges[0], _cross(edges[1], edges[2])))
    return _interval(cell_volume * counts["solid"], cell_volume * (counts["solid"] + counts["boundary"]))


class _Search:
    def __init__(self, first, second, max_pairs):
        self.first, self.second = first, second
        self.a_volumes, self.b_volumes = _subtree_volumes(first), _subtree_volumes(second)
        self.aligned = first.frame.aligned and second.frame.aligned
        self.max_pairs = max_pairs
        self.tests = self.untested = self.candidates = 0
        self.witness = None
        self.recheck = []

    def suggest(self, a, b, dimension, bound, reason):
        self.candidates += 1
        # Keep the largest unresolved pairs without retaining a dense product.
        item = (dimension, bound, -self.candidates, a, b, reason)
        if len(self.recheck) < 16:
            heappush(self.recheck, item)
        elif item > self.recheck[0]:
            heapreplace(self.recheck, item)

    def visit(self, a, b, parent_dim=3):
        """Bound the four overlap volumes and the realized/possible maximal dimension."""
        caps = tuple(min(x, y) for x, y in product(self.a_volumes[a], self.b_volumes[b]))
        if self.tests >= self.max_pairs:
            self.untested += 1
            self.suggest(a, b, parent_dim, caps[3] if parent_dim == 3 else 0, "pair_budget_reached")
            return _ZERO, caps if parent_dim == 3 else _ZERO, -1, parent_dim
        self.tests += 1
        coarse = _bounds_intersection(self.first.geometry(a), self.second.geometry(b))
        if coarse.dimension < 0:
            return _ZERO, _ZERO, -1, -1
        if a.children or b.children:
            if not b.children or a.children and self.first.width / (1 << a.depth) >= self.second.width / (1 << b.depth):
                children = ((child, b) for child in a.children)
            else:
                children = ((a, child) for child in b.children)
            bounds = [self.visit(left, right, coarse.dimension) for left, right in children]
            lows = tuple(map(sum, zip(*(v[0] for v in bounds))))
            highs = tuple(min(sum(parts), cap, coarse.volume)
                          for parts, cap in zip(zip(*(v[1] for v in bounds)), caps))
            return lows, highs, max(v[2] for v in bounds), max(v[3] for v in bounds)

        geometry = coarse if self.aligned else _oriented_intersection(self.first.oriented_box(a), self.second.oriented_box(b))
        dim = geometry.dimension
        solid_a, solid_b = a.solid is a, b.solid is b
        values = (geometry.volume if solid_a and solid_b else 0, geometry.volume if solid_a else 0,
                  geometry.volume if solid_b else 0, geometry.volume)
        known = dim if solid_a and solid_b else -1
        if known >= 0 and (self.witness is None or known > self.witness["dimension"]):
            self.witness = {"dimension": known, "a": _address(a), "b": _address(b),
                            "world_point_m": list(map(float, geometry.point)),
                            "world_point_exact_m": list(map(str, geometry.point))}
            if known == 2:
                self.witness["face_area_interval_m2"] = list(distance_interval(geometry.area_squared))
        if dim > known:
            self.suggest(a, b, dim, geometry.volume, "uncertain_occupancy")
        return values, values, known, dim


def compare_cell_material(tree_a, walk_a, pose_a, tree_b, walk_b, pose_b, *, max_pairs=4096):
    """Bound material volume operations and the dimension of the closed intersection.

    Inner/outer differences follow I_a \\ O_b ⊆ A \\ B ⊆ O_a \\ I_b. The
    intersection dimension equals the maximum over all intersecting cell
    pairs. A purely boundary contact is certified only after all possible
    higher-dimensional contacts have been excluded.
    """
    if type(max_pairs) is not int or not 1 <= max_pairs <= 65536:
        raise WorldError("max_pairs must be an integer from 1 through 65536")
    first, second = CellCover(tree_a, walk_a, pose_a), CellCover(tree_b, walk_b, pose_b)
    search = _Search(first, second, max_pairs)
    va = search.a_volumes.get(first.root, (0, 0))
    vb = search.b_volumes.get(second.root, (0, 0))
    if first.root and second.root:
        lower, upper, dim_lo, dim_hi = search.visit(first.root, second.root)
    else:
        lower, upper, dim_lo, dim_hi = _ZERO, _ZERO, -1, -1
    recheck = []
    next_pair_action = "increase_max_pairs" if max_pairs < 65536 else "query_pending_pairs_separately"
    frontiers = [{(r["depth"], r["morton"]) for r in w["frontier"]} for w in (walk_a, walk_b)]
    for dim, bound, _, a, b, reason in sorted(search.recheck, reverse=True):
        actions = {}
        if reason == "uncertain_occupancy":
            for side, node, frontier in zip(("a", "b"), (a, b), frontiers):
                if node.solid is not node:
                    actions[side] = ("read_stored_subtree" if (node.depth, node.morton) in frontier
                                     else "resolve_leaf_evidence")
        recheck.append({"a": _address(a), "b": _address(b), "possible_dimension": dim,
                        "recheck_sides": list(actions), "side_actions": actions, "reason": reason,
                        "next_action": "recheck_occupancy" if actions else next_pair_action,
                        "overlap_upper_m3": _float_enclosure(bound)[1]})
    reason = "cover_pairs_resolved"
    if search.untested:
        reason = "pair_budget_reached"
    elif walk_a["frontier"] or walk_b["frontier"]:
        reason = "selection_budget_reached"
    elif search.candidates:
        reason = "occupancy_resolution_limit"
    return {"status": _STATUS[dim_lo] if dim_lo == dim_hi else "unresolved",
            "intersection_dimension_interval": [dim_lo, dim_hi],
            "overlap_volume_interval_m3": _interval(lower[0], upper[3]),
            "a_minus_b_volume_interval_m3": _interval(max(0, va[0] - upper[1]), va[1] - lower[2]),
            "b_minus_a_volume_interval_m3": _interval(max(0, vb[0] - upper[2]), vb[1] - lower[1]),
            "contact_witness": search.witness, "pair_tests": search.tests, "max_pairs": max_pairs,
            "unexamined_pair_count": search.untested, "pair_retry_action": next_pair_action if search.untested else None,
            "recheck_pairs": recheck, "recheck_pair_count": search.candidates, "stop_reason": reason}
