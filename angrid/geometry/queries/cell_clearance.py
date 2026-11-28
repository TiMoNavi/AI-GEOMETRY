"""Bound material-to-material separation using only two walked cell selections."""

from fractions import Fraction

from ...core.errors import WorldError
from ..assets.adaptive import Frontier
from ..spatial.cell_cover import CellCover
from ..spatial.oriented_box import closest_pair
from .queries import distance_interval


def _aabb_pair(first, second):
    """Closest points of two closed axis-aligned boxes and their squared distance."""
    point_a, point_b = [], []
    for low_a, high_a, low_b, high_b in zip(*first, *second):
        point_a.append(min(high_a, max(low_a, low_b)))
        point_b.append(min(high_b, max(low_b, low_a)))
    squared = sum((a - b) ** 2 for a, b in zip(point_a, point_b))
    return squared, point_a, point_b


def _witness(node, point):
    return {"depth": node.depth, "morton": node.morton, "world_point_m": list(map(float, point))}


def _address_pair(node_a, node_b):
    return {"a": {"depth": node_a.depth, "morton": node_a.morton},
            "b": {"depth": node_b.depth, "morton": node_b.morton}}


def measure_material_clearance(tree_a, walk_a, pose_a, tree_b, walk_b, pose_b, *, max_pairs=4096):
    """Search the two disjoint outer covers and certify an upper bound with solid leaves.

    Poses are (rotation_axes, translation_m) in a common world frame. A missing
    upper bound leaves material existence or its attainable separation unresolved.
    A zero distance is compatible with containment, touching, and positive overlap.
    """
    if type(max_pairs) is not int or max_pairs < 1:
        raise WorldError("max_pairs must be a positive integer")
    a, b = CellCover(tree_a, walk_a, pose_a), CellCover(tree_b, walk_b, pose_b)
    result = {"geometry_basis": "stored_octree_cells", "distance_kind": "material_set",
              "observed_solid_witness": {"moving": a.root is not None and a.root.solid is not None,
                                         "fixed": b.root is not None and b.root.solid is not None},
              "distance_interval_m": None, "upper_witness": None, "lower_candidate": None, "pair_tests": 0,
              "stop_reason": "empty_material_cover"}
    if a.root is None or b.root is None:
        result["interference"] = {"status": "empty", "basis": "empty_material_cover"}
        return result

    # Every queued or untested child pair inherits a certified lower bound.
    queue = Frontier()
    best_upper = None
    settled_lower = None

    def evaluate(node_a, node_b):
        nonlocal best_upper, settled_lower
        result["pair_tests"] += 1
        lower, point_a, point_b = _aabb_pair(a.geometry(node_a), b.geometry(node_b))
        if best_upper is not None and lower >= best_upper:
            return
        if node_a.children or node_b.children:
            queue.push(lower, (node_a, node_b))
            return
        if node_a.solid is not None and node_b.solid is not None:
            if not (a.frame.aligned and b.frame.aligned):
                lower, point_a, point_b = closest_pair(a.oriented_box(node_a), b.oriented_box(node_b))
            if best_upper is None or lower < best_upper:
                best_upper = lower
                result["upper_witness"] = {"a": _witness(node_a, point_a), "b": _witness(node_b, point_b)}
                if lower == 0 and a.oriented_box(node_a).interiors_overlap(b.oriented_box(node_b)):
                    result["interference"] = {"status": "positive_volume_overlap",
                                              "basis": "solid_cell_interiors_intersect",
                                              "witness": _address_pair(node_a, node_b)}
        if settled_lower is None or lower < settled_lower:
            settled_lower = lower
            result["lower_candidate"] = _address_pair(node_a, node_b)

    # One actual solid pair supplies an attainable bound even under a one-pair budget.
    seed_a, seed_b = a.root.solid, b.root.solid
    if seed_a is not None and seed_b is not None:
        evaluate(seed_a, seed_b)
    if seed_a is not a.root or seed_b is not b.root:
        queue.push(Fraction(0), (a.root, b.root))

    budget_floor = None
    while queue:
        lower, (node_a, node_b) = queue.pop()
        if best_upper is not None and lower >= best_upper:
            break
        if (settled_lower is not None and lower >= settled_lower
                and (node_a.solid is None or node_b.solid is None)):
            continue
        if not node_a.children and not node_b.children:
            children = ((node_a, node_b),)
        elif not node_b.children or (node_a.children and
                                     a.width / (1 << node_a.depth) >= b.width / (1 << node_b.depth)):
            children = ((child, node_b) for child in node_a.children)
        else:
            children = ((node_a, child) for child in node_b.children)
        for child_a, child_b in children:
            if child_a is seed_a and child_b is seed_b:
                continue
            if result["pair_tests"] >= max_pairs:
                budget_floor = lower
                if settled_lower is None or lower < settled_lower:
                    result["lower_candidate"] = _address_pair(node_a, node_b)
                break
            evaluate(child_a, child_b)
        if budget_floor is not None:
            break

    lower = min(value for value in (best_upper, settled_lower, budget_floor) if value is not None)
    result["distance_interval_m"] = [distance_interval(lower)[0],
                                     distance_interval(best_upper)[1] if best_upper is not None else None]
    if lower > 0:
        result["interference"] = {"status": "separated", "basis": "positive_outer_cover_distance",
                                  "distance_lower_m": result["distance_interval_m"][0]}
    elif "interference" not in result:
        result["interference"] = {"status": "unresolved", "basis": "no_strict_separation_or_interior_witness"}
    if lower == best_upper:
        result["stop_reason"] = "bounds_met"
    elif budget_floor is not None:
        result["stop_reason"] = "pair_budget_reached"
    elif walk_a["frontier"] or walk_b["frontier"]:
        result["stop_reason"] = "selection_budget_reached"
    else:
        result["stop_reason"] = "occupancy_resolution_limit"
    return result
