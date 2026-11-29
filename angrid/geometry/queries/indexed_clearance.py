"""Best-first distance between two posed selections, reading indexed nodes on demand."""

from dataclasses import dataclass
from fractions import Fraction

from ...core.errors import WorldError
from ..assets.adaptive import Frontier
from ..assets.voxel_assets import _cell_bounds, _decode_morton
from ..spatial.oriented_box import BoxFrame, closest_pair
from .cell_clearance import _aabb_pair, _address_pair, _witness
from .cell_selection import _selected_children, normalize_regions
from .queries import distance_interval


@dataclass(eq=False)
class _Cell:
    depth: int
    morton: int
    targets: object
    state: str | None
    low: tuple
    high: tuple
    bounds: tuple
    children: tuple = ()
    decoded: bool = False


class _SelectionTree:
    def __init__(self, target):
        self.tree = target.tree
        self.read = target.read_node
        self.regions = normalize_regions(target.regions, self.tree["max_depth"])
        regions = [(r["depth"], r["morton"]) for r in self.regions]
        self.origin = tuple(map(Fraction, self.tree["origin_m"]))
        self.width = Fraction(self.tree["root_size_m"])
        self.frame = BoxFrame({"rotation_axes": target.pose[0], "translation_m": target.pose[1]})
        self.root = self.cell(0, 0, None if regions == [(0, 0)] else regions, None) if regions else None
        self.reads = 0
        self.solid = None
        self.seed_stack = [self.root] if self.root is not None else []

    def cell(self, depth, morton, targets, state):
        width = self.width / (1 << depth)
        low = tuple(o + i * width for o, i in zip(self.origin, _decode_morton(morton, depth)))
        high = tuple(x + width for x in low)
        return _Cell(depth, morton, targets, state, low, high, self.frame.bounds(low, high))

    def decode(self, cell):
        if cell.decoded:
            return
        if cell.state is None:
            record = self.read(cell.depth, cell.morton)
            if record is None:
                raise WorldError("octree index is missing a stored cell")
            self.reads += 1
            if "child_mask" in record:
                default = self.tree["default_leaf_state"]
                children = []
                for octant, subset in _selected_children(cell.depth, cell.morton, cell.targets):
                    state = None if record["child_mask"] & (1 << octant) else default
                    if state != "empty":
                        children.append(self.cell(cell.depth + 1, cell.morton * 8 + octant, subset, state))
                cell.children = tuple(children)
                cell.state = "mixed" if children else "empty"
            else:
                cell.state = record["state"]
        if cell.targets and cell.state not in ("mixed", "empty"):
            state = "unknown" if cell.state == "boundary" else cell.state
            cell.children = tuple(self.cell(d, m, None, state) for d, m in cell.targets)
            cell.state = "mixed"
        if self.solid is None and cell.state == "solid":
            self.solid = cell
            self.seed_stack.clear()
        cell.decoded = True

    def find_solid(self, max_visits):
        # DFS reaches an interior even when many broad-phase pairs have the same small lower bound.
        # Both searches share these very same cells and their decoded children.
        for _ in range(max_visits):
            if self.solid is not None or not self.seed_stack:
                break
            cell = self.seed_stack.pop()
            self.decode(cell)
            self.seed_stack.extend(reversed(cell.children))

    def box(self, cell):
        return self.frame.cube(cell.low, self.width / (1 << cell.depth))


class IndexedClearance:
    """A page retains the heap, decoded nodes and the best attainable solid pair."""
    def __init__(self, moving, fixed):
        self.a = _SelectionTree(moving)
        self.b = _SelectionTree(fixed)
        self.queue = Frontier()
        if self.a.root and self.b.root:
            self.queue.push(Fraction(0), (self.a.root, self.b.root, False))
        self.outer_min = self.upper = self.outer_pair = self.upper_witness = None
        self.overlap = None
        self.tests = 0
        self.pruned = 0
        self.pages = 0

    def _leaf_pair(self, a, b, lower, events):
        previous_witness = self.upper_witness
        if a.state == b.state == "solid":
            if self.a.frame.aligned and self.b.frame.aligned:
                lower, pa, pb = _aabb_pair(a.bounds, b.bounds)
            else:
                lower, pa, pb = closest_pair(self.a.box(a), self.b.box(b))
            if self.upper is None or lower < self.upper:
                self.upper = lower
                self.upper_witness = {"a": _witness(a, pa), "b": _witness(b, pb)}
                if lower == 0 and self.a.box(a).interiors_overlap(self.b.box(b)):
                    self.overlap = _address_pair(a, b)
        if self.outer_min is None or lower < self.outer_min:
            self.outer_min, self.outer_pair = lower, (a, b)
        self._record_pair_event(events, "measure", a, b, lower,
                                new_witness=self.upper_witness is not previous_witness)

    def advance(self, *, max_nodes, max_pairs, events=None):
        initial = self.a.reads, self.b.reads
        start = self.tests
        self.pages += 1
        if self.upper is None and self.queue:
            # Reserve some of every page for pair traversal, including alternating one-node pages.
            quota = min(64, (max_nodes + 1) // 2) if max_nodes > 1 or self.pages % 2 else 0
            self.a.find_solid(quota)
            self.b.find_solid(quota)
            if self.a.solid is not None and self.b.solid is not None:
                self.tests += 1
                self._leaf_pair(self.a.solid, self.b.solid, Fraction(0), events)
        reason = None
        while self.queue:
            floor, (a, b, bounded) = self.queue.peek()
            if self.upper is not None and floor >= self.upper:
                self.pruned += len(self.queue)
                if self.queue:
                    _, (a, b, _) = self.queue.peek()
                    self._record_pair_event(events, "prune", a, b, floor, reason="lower_bound_reaches_witness")
                self.queue = Frontier()
                break
            if not bounded and self.tests - start >= max_pairs:
                reason = "pair_budget_reached"
                break
            if bounded and any(cell.state is None and tree.reads - before >= max_nodes
                               for tree, cell, before in ((self.a, a, initial[0]), (self.b, b, initial[1]))):
                reason = "selection_budget_reached"
                break
            self.queue.pop()
            if not bounded:
                self.tests += 1
                lower = _aabb_pair(a.bounds, b.bounds)[0]
                self._record_pair_event(events, "visit", a, b, lower, reason="compare_outer_bounds")
                if self.upper is None or lower < self.upper:
                    self.queue.push(lower, (a, b, True))
                else:
                    self.pruned += 1
                    self._record_pair_event(events, "prune", a, b, lower, reason="lower_bound_exceeds_witness")
                continue
            self.a.decode(a)
            if a.state == "empty":
                self._record_pair_event(events, "reject", a, b, floor, reason="moving_cell_empty")
                continue
            self.b.decode(b)
            if b.state == "empty":
                self._record_pair_event(events, "reject", a, b, floor, reason="obstacle_cell_empty")
                continue
            if not a.children and not b.children:
                self._leaf_pair(a, b, floor, events)
                continue
            if (self.outer_min is not None and floor >= self.outer_min and
                    (a.state in ("unknown", "boundary") or b.state in ("unknown", "boundary"))):
                self.pruned += 1
                self._record_pair_event(events, "prune", a, b, floor, reason="uncertain_cells_cannot_improve_bound")
                continue
            self._record_pair_event(events, "expand", a, b, floor)
            split_a = a.children and (not b.children or
                      self.a.width / (1 << a.depth) >= self.b.width / (1 << b.depth))
            children = ((c, b) for c in a.children) if split_a else ((a, c) for c in b.children)
            for first, second in children:
                self.queue.push(floor, (first, second, False))

        lower, pair = self.outer_min, self.outer_pair
        if self.queue and (lower is None or self.queue.lower_bound < lower):
            lower, (a, b, _) = self.queue.peek()
            pair = a, b
        result = {"distance_kind": "material_set", "distance_interval_m": None,
                  "lower_candidate": _address_pair(*pair) if pair else None,
                  "upper_witness": self.upper_witness, "pair_tests": self.tests - start,
                  "total_pair_tests": self.tests, "pending_pairs": len(self.queue),
                  "pruned_pairs_total": self.pruned,
                  "observed_solid_witness": {"moving": self.a.solid is not None, "fixed": self.b.solid is not None}}
        if lower is None:
            result.update(stop_reason="empty_material_cover", interference={"status": "empty", "basis": "empty_material_cover"})
            return result, False
        lo = distance_interval(lower)[0]
        hi = None if self.upper is None else distance_interval(self.upper)[1]
        result["distance_interval_m"] = [lo, hi]
        result["stop_reason"] = reason or ("bounds_met" if lower == self.upper else "occupancy_resolution_limit")
        if self.overlap:
            result["interference"] = {"status": "positive_volume_overlap", "basis": "solid_cell_interiors_intersect",
                                      "witness": self.overlap}
        elif lower > 0:
            result["interference"] = {"status": "separated", "basis": "positive_outer_cover_distance", "distance_lower_m": lo}
        else:
            result["interference"] = {"status": "unresolved", "basis": "no_strict_separation_or_interior_witness"}
        if result["stop_reason"] == "occupancy_resolution_limit":
            result["refinement_regions"] = [{"side": side, "depth": c.depth, "morton": c.morton,
                "region_m": _cell_bounds(tree.tree, c.depth, c.morton), "state": c.state}
                for side, tree, c in zip(("moving", "fixed"), (self.a, self.b), pair) if c.state != "solid"]
        return result, bool(self.queue)

    def _record_pair_event(self, events, action, moving, obstacle, lower, *, reason=None, new_witness=False):
        if events is None:
            return
        event = {"action": action, "reason": reason,
                 "targets": [
                     {"role": "moving", "depth": moving.depth, "morton": moving.morton,
                      "state": moving.state},
                     {"role": "obstacle", "depth": obstacle.depth, "morton": obstacle.morton,
                      "state": obstacle.state},
                 ],
                 "lower_bound_m": distance_interval(lower)[0],
                 "upper_witness_m": distance_interval(self.upper)[1] if self.upper is not None else None,
                 "distance_unit": "m",
                 "pair_tests": self.tests, "pending_pairs": len(self.queue), "pruned_pairs": self.pruned}
        if new_witness:
            points = [self.upper_witness[side]["world_point_m"] for side in ("a", "b")]
            event["evidence"] = {"points": points, "segments": [points]}
        events.append(event)
