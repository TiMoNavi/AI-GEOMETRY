"""Exact threshold test on two immutable, translated, axis-aligned material covers."""

from dataclasses import dataclass
from fractions import Fraction
from heapq import heappop, heappush
from itertools import count
from math import lcm


@dataclass(frozen=True)
class _Region:
    cell: object
    lo: tuple
    width: int


def _frame(tree, translation):
    if len(translation) != 3:
        raise ValueError("translation must have three coordinates")
    origin = tuple(Fraction(a) + Fraction(b) for a, b in zip(tree.origin_m, translation))
    return origin, Fraction(tree.root_size_m)


def _children(tree, region):
    width = region.width // 2
    for cell in tree.children(region.cell):
        octant = cell.morton & 7
        lo = tuple(x + width * ((octant >> i) & 1) for i, x in enumerate(region.lo))
        yield _Region(cell, lo, width)


def _distance_sq(a, b):
    return sum(max(0, u - v - b.width, v - u - a.width) ** 2 for u, v in zip(a.lo, b.lo))


def _nearest_points(a, b):
    a_point = [min(u + a.width, max(u, v)) for u, v in zip(a.lo, b.lo)]
    b_point = [min(v + b.width, max(v, u)) for u, v in zip(a.lo, b.lo)]
    return a_point, b_point


def _addresses(a, b):
    return [[n.cell.depth, n.cell.morton] for n in (a, b)]


def clearance_at_least(tree_a, tree_b, threshold_m, *, translation_a=(0, 0, 0),
                       translation_b=(0, 0, 0), max_visits=4096, record_proof=False):
    """Decide whether every material pair is at least threshold_m apart.

    Roots cover all material being compared; regions outside their roots are excluded
    from the question. This universal predicate holds vacuously for an empty cover.
    Unknown and boundary leaves constrain the lower bound only. Closed solid cubes
    supply material witnesses. The result concerns stored occupancy, not source
    triangles or clearance between surfaces of a pair of nested solid objects.

    Exact inputs may be Fraction, decimal strings, or integers. Floating inputs
    denote their stored binary values. max_visits limits popped pairs; each visit
    enqueues at most eight children. Bounds are squared metres, exact rational strings.
    """
    threshold = Fraction(threshold_m)
    if threshold < 0 or type(max_visits) is not int or max_visits < 0:
        raise ValueError("threshold and integer visit budget must be nonnegative")
    frames = [_frame(tree_a, translation_a), _frame(tree_b, translation_b)]
    numbers = [threshold]
    for tree, (origin, width) in zip((tree_a, tree_b), frames):
        numbers.extend((*origin, width / (1 << tree.max_depth)))
    scale = lcm(*(v.denominator for v in numbers))
    threshold_sq = int(threshold * scale) ** 2
    scale_sq = scale ** 2

    roots = [_Region(tree.root, tuple(int(v * scale) for v in origin), int(width * scale))
             for tree, (origin, width) in zip((tree_a, tree_b), frames)]
    queue = []
    order = count()
    stats = dict(popped=0, expanded=0, queued=0, pruned_empty=0, pruned_bound=0,
                 resolution_pairs=0, frontier_peak=0)
    cover = []
    settled = None
    upper = None
    witness = None

    def exact_sq(value):
        return str(Fraction(value, scale_sq))

    def schedule(a, b):
        if tree_a.states(a.cell) == {"empty"} or tree_b.states(b.cell) == {"empty"}:
            stats["pruned_empty"] += 1
            if record_proof:
                cover.append({"pair": _addresses(a, b), "reason": "empty"})
            return
        heappush(queue, (_distance_sq(a, b), next(order), a, b))
        stats["queued"] += 1
        stats["frontier_peak"] = max(stats["frontier_peak"], len(queue))

    def settle(lower, a, b, reason):
        nonlocal settled
        if settled is None or lower < settled[0]:
            settled = lower, a, b
        if record_proof:
            cover.append({"pair": _addresses(a, b), "reason": reason, "lower_sq_m2": exact_sq(lower)})

    schedule(*roots)
    status, reason = "certified", "outer_cover_separated"
    while queue:
        lower, _, a, b = queue[0]
        if lower >= threshold_sq:
            # The heap minimum bounds every pending pair, including its descendants.
            stats["pruned_bound"] = len(queue)
            break
        if stats["popped"] >= max_visits:
            status, reason = "unresolved", "visit_budget"
            break
        heappop(queue)
        stats["popped"] += 1
        a_state, b_state = tree_a.state(a.cell), tree_b.state(b.cell)
        if a_state == "solid" and b_state == "solid":
            upper = lower
            pts = _nearest_points(a, b)
            witness = {"pair": _addresses(a, b),
                       "points_m": [[str(Fraction(v, scale)) for v in point] for point in pts]}
            settle(lower, a, b, "solid_pair")
            status, reason = "excluded", "solid_pair_below_threshold"
            break
        if a_state != "branch" and b_state != "branch":
            settle(lower, a, b, "boundary_or_unknown")
            stats["resolution_pairs"] += 1
            continue
        stats["expanded"] += 1
        if b_state != "branch" or (a_state == "branch" and a.width >= b.width):
            for child in _children(tree_a, a):
                schedule(child, b)
        else:
            for child in _children(tree_b, b):
                schedule(a, child)

    if status == "certified" and stats["resolution_pairs"]:
        status, reason = "unresolved", "boundary_or_unknown"
    if status == "certified" and not stats["queued"]:
        reason = "empty_material_cover"
    candidates = []
    if queue:
        lower, _, a, b = queue[0]
        candidates.append((lower, a, b))
    if settled is not None:
        candidates.append(settled)
    best = min(candidates, key=lambda v: v[0], default=None)
    result = {
        "predicate": "all_material_pairs_at_least", "threshold_m": str(threshold),
        "status": status, "reason": reason, "lower_sq_m2": exact_sq(best[0]) if best else None,
        "upper_sq_m2": exact_sq(upper) if upper is not None else None, "witness": witness,
        "lower_candidate": _addresses(best[1], best[2]) if best else None,
        "subjects": [{"asset_ref": tree.asset_ref, "part_id": tree.part_id,
                      "translation_m": [str(Fraction(v)) for v in move]}
                     for tree, move in ((tree_a, translation_a), (tree_b, translation_b))],
        "frontier_count": len(queue), "counts": stats,
    }
    if record_proof:
        result["terminal_cover"] = cover
        result["frontier"] = [{"pair": _addresses(a, b), "lower_sq_m2": exact_sq(lo)}
                              for lo, _, a, b in sorted(queue)]
    return result
