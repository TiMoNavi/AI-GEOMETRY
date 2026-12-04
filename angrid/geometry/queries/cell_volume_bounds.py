"""Bound material volume by resolving the largest remaining dyadic contribution."""

from fractions import Fraction
import heapq

from ...core.errors import WorldError
from ..assets.volume import MAX_VOLUME_PAGE_NODES, keep_uncertain_leaf
from ..assets.voxel_assets import _cell_bounds
from .cell_measurements import _interval
from .cell_selection import _selected_children, normalize_regions


class CellVolumeBounds:
    def __init__(self, tree, read_node, regions, tolerance_m3, root_summary=None):
        self.tree = tree
        self.read = read_node
        self.depth = tree["max_depth"]
        self.unit = (Fraction(tree["root_size_m"]) / (1 << self.depth)) ** 3
        self.tolerance = Fraction(tolerance_m3)
        self.tolerance_units = self.tolerance // self.unit
        self.regions = normalize_regions(regions, self.depth)
        targets = [(r["depth"], r["morton"]) for r in self.regions]
        self.unread = sum(self._units(depth) for depth, _ in targets)
        self.unknown = self.solid = self.visits = self.leaf_count = 0
        self.examples = []
        self.summary = root_summary if targets == [(0, 0)] else None
        self.queue = [(-self.unread, 0, 0, None if targets == [(0, 0)] else targets)] if targets else []

    def _units(self, depth):
        return 1 << (3 * (self.depth - depth))

    def _classify(self, units, state, depth, morton):
        if state == "solid":
            self.solid += units
        elif state in ("boundary", "unknown"):
            self.unknown += units
            self.leaf_count += 1
            keep_uncertain_leaf(self.examples, units, depth, morton, state)
        elif state != "empty":
            raise WorldError("invalid occupancy in volume query")

    def advance(self, *, max_nodes):
        if type(max_nodes) is not int or not 1 <= max_nodes <= MAX_VOLUME_PAGE_NODES:
            raise WorldError(f"max_nodes must be an integer from 1 through {MAX_VOLUME_PAGE_NODES}")
        visited = 0
        summary, self.summary = self.summary, None
        # Preserve pages and tolerance-driven early stops, including exact equality.
        summarized = (summary is not None and summary["node_count"] <= max_nodes
                      and summary["uncertain_units"] > self.tolerance_units)
        if summarized:
            self.unread = 0
            self.solid = summary["solid_units"]
            self.unknown = summary["uncertain_units"]
            self.leaf_count = summary["uncertain_leaf_count"]
            self.examples = [(self._units(d), -d, -m, state) for d, m, state in summary["largest_leaves"]]
            self.queue.clear()
        while self.queue and visited < max_nodes and self.unread + self.unknown > self.tolerance_units:
            neg_units, depth, morton, targets = heapq.heappop(self.queue)
            units = -neg_units
            node = self.read(depth, morton)
            if node is None:
                raise WorldError("stored volume query encountered a missing octree node")
            self.unread -= units
            self.visits += 1
            visited += 1
            if "child_mask" not in node:
                self._classify(units, node["state"], depth, morton)
                continue
            for octant, children in _selected_children(depth, morton, targets):
                child_units = (self._units(depth + 1) if children is None
                               else sum(self._units(d) for d, _ in children))
                code = morton * 8 + octant
                if node["child_mask"] & (1 << octant):
                    heapq.heappush(self.queue, (-child_units, depth + 1, code, children))
                    self.unread += child_units
                else:
                    self._classify(child_units, self.tree["default_leaf_state"], depth + 1, code)
        unresolved = self.unread + self.unknown
        met = unresolved <= self.tolerance_units
        needs_page = bool(self.queue) and not met
        examples = []
        for units, neg_depth, neg_morton, state in sorted(self.examples, reverse=True):
            depth, morton = -neg_depth, -neg_morton
            examples.append({"depth": depth, "morton": morton, "state": state,
                             "region_m": [list(row) for row in _cell_bounds(self.tree, depth, morton)],
                             "uncertainty_upper_m3": _interval(0, units * self.unit)[1]})
        return {
            **({"volume_summary_used": True} if summarized else {}),
            "volume_interval_m3": _interval(self.solid * self.unit, (self.solid + unresolved) * self.unit),
            "unread_volume_upper_m3": _interval(0, self.unread * self.unit)[1],
            "leaf_uncertainty_upper_m3": _interval(0, self.unknown * self.unit)[1],
            "uncertain_leaf_count": self.leaf_count, "largest_uncertain_leaves": examples,
            "tolerance_m3": float(self.tolerance), "met_tolerance": met,
            "visited_nodes_this_page": visited, "visited_nodes_total": self.visits,
            "pending_nodes": len(self.queue),
            "stop_reason": "tolerance_met" if met else "node_budget" if needs_page else "stored_cell_resolution",
        }, needs_page
