"""Evidence-preserving same-level sparse voxel DAG and finite-segment leaf stepping."""

from array import array
from fractions import Fraction
from math import ceil, floor, isfinite

from angrid.geometry.assets.voxel_assets import MAX_OCTREE_DEPTH, _morton_path


STATES = ("branch", "empty", "solid", "boundary", "unknown")


class VoxelDAG:
    """Read view over the explicitly stored nodes of one expanded, validated part."""

    def __init__(self, tree):
        self.max_depth = tree["max_depth"]
        if not 0 <= self.max_depth <= MAX_OCTREE_DEPTH:
            raise ValueError("unsupported tree depth")
        self.default = tree["default_leaf_state"]
        self.origin = tuple(map(Fraction, tree["origin_m"]))
        self.size = Fraction(tree["root_size_m"])
        self._state = bytearray()
        self._mask = bytearray()
        self._start = array("I")
        self._links = array("I")
        self._faces = array("I")
        self._ref_count = array("I")
        levels = [[] for _ in range(self.max_depth + 1)]
        for node in tree["nodes"]:
            levels[node["depth"]].append(node)
        self._logical_nodes = len(tree["nodes"])
        children = {}
        for rows in reversed(levels):
            by_value = {}
            current = {}
            for row in rows:
                code = row["morton"]
                mask = row.get("child_mask", 0)
                state = STATES.index(row.get("state", "branch"))
                refs = tuple(row.get("surface_refs", ()))
                links = tuple(children[code * 8 + i] for i in range(8) if mask & (1 << i))
                key = (mask, state, refs, links)
                slot = by_value.get(key)
                if slot is None:
                    slot = by_value[key] = len(self._state)
                    self._state.append(state)
                    self._mask.append(mask)
                    self._start.append(len(self._links) if mask else len(self._faces))
                    self._ref_count.append(len(refs))
                    self._links.extend(links)
                    self._faces.extend(refs)
                current[code] = slot
            children = current
        self._root = children[0]

    def _locate(self, depth, morton):
        slot = self._root
        for level in range(depth):
            mask = self._mask[slot]
            if not mask:
                return level, slot
            octant = (morton >> (3 * (depth - level - 1))) & 7
            bit = 1 << octant
            if not mask & bit:
                return level + 1, None
            slot = self._links[self._start[slot] + (mask & (bit - 1)).bit_count()]
        return depth, slot

    def _node(self, slot):
        if self._mask[slot]:
            return {"child_mask": self._mask[slot]}
        result = {"state": STATES[self._state[slot]]}
        if self._ref_count[slot]:
            start = self._start[slot]
            result["surface_refs"] = self._faces[start:start + self._ref_count[slot]].tolist()
        return result

    def read(self, depth, morton):
        """Exact address lookup; descendants of a logical leaf have no stored row."""
        if (type(depth) is not int or not 0 <= depth <= self.max_depth or type(morton) is not int
                or not 0 <= morton < 1 << (3 * depth)):
            raise ValueError("invalid Morton address")
        level, slot = self._locate(depth, morton)
        return self._node(slot) if level == depth and slot is not None else None

    def stats(self):
        arrays = (self._links, self._faces, self._ref_count, self._start)
        return {"logical_nodes": self._logical_nodes, "unique_nodes": len(self._state),
                "child_links": len(self._links), "array_bytes": len(self._state) + len(self._mask)
                + sum(len(a) * a.itemsize for a in arrays)}


def _point(values):
    if not isinstance(values, (list, tuple)) or len(values) != 3:
        raise ValueError("segment endpoints require three finite local metre coordinates")
    if any(isinstance(v, bool) or not isinstance(v, (int, float, Fraction)) for v in values):
        raise ValueError("segment endpoint coordinates must be numbers")
    if any(isinstance(v, float) and not isfinite(v) for v in values):
        raise ValueError("segment endpoint coordinates must be finite")
    return tuple(map(Fraction, values))


def trace_segment(dag, start, end):
    """Enumerate positive-length segments in half-open cells, clipped to the tree root."""
    n = 1 << dag.max_depth
    scale = n / dag.size
    start, end = _point(start), _point(end)
    origin = tuple((x - lo) * scale for x, lo in zip(start, dag.origin))
    delta = tuple((b - a) * scale for a, b in zip(start, end))
    intervals = []
    result = {"coordinate_space": "asset_local", "parameterization": "start+t*(end-start)",
              "intervals": intervals, "first_possible": None, "first_solid": None}
    if not any(delta):
        return result
    tick, stop = Fraction(0), Fraction(1)
    for x, dx in zip(origin, delta):
        if dx:
            enter, leave = sorted((-x / dx, (n - x) / dx))
            tick, stop = max(tick, enter), min(stop, leave)
        elif not 0 <= x < n:
            return result
    while tick < stop:
        # For negative motion exactly at a face, pick the cell just below it.
        cell = [ceil(x + dx * tick) - 1 if dx < 0 else floor(x + dx * tick)
                for x, dx in zip(origin, delta)]
        code = _morton_path(cell, dag.max_depth)
        depth, slot = dag._locate(dag.max_depth, code)
        remaining = dag.max_depth - depth
        width = 1 << remaining
        next_tick = stop
        for i, x, dx in zip(cell, origin, delta):
            if dx:
                wall = ((i >> remaining) + (dx > 0)) * width
                next_tick = min(next_tick, (wall - x) / dx)
        node = dag._node(slot) if slot is not None else {"state": dag.default}
        item = dict(node, depth=depth, morton=code >> (remaining * 3), stored=slot is not None,
                    t_enter=str(tick), t_exit=str(next_tick))
        intervals.append(item)
        if result["first_possible"] is None and item["state"] != "empty":
            result["first_possible"] = item
        if result["first_solid"] is None and item["state"] == "solid":
            result["first_solid"] = item
        tick = next_tick
    return result
