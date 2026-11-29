"""Sparse material hierarchy over a disjoint walk and its unread frontier."""

from dataclasses import dataclass
from fractions import Fraction
from itertools import groupby

from ..assets.voxel_assets import _decode_morton
from .oriented_box import BoxFrame


@dataclass(eq=False)
class _Node:
    depth: int
    morton: int
    children: tuple = ()
    solid: object = None  # A known solid leaf in this subtree, if one exists.


class CellCover:
    """Posed octree bounds, oriented cubes and witnesses shared by spatial queries."""

    def __init__(self, tree, walk, pose):
        self.origin = tuple(map(Fraction, tree["origin_m"]))
        self.width = Fraction(tree["root_size_m"])
        self.frame = BoxFrame({"rotation_axes": pose[0], "translation_m": pose[1]})
        self.bounds = {}
        self.boxes = {}
        addresses = [cell for cell in walk["cells"] if cell["state"] != "empty"]
        addresses.extend(walk["frontier"])
        max_depth = tree["max_depth"]
        # Sort by the first finest-level Morton address covered by each disjoint region.
        records = sorted((r["morton"] << (3 * (max_depth - r["depth"])), r) for r in addresses)

        def subtree(group):
            if len(group) == 1:
                cell = group[0][1]
                node = _Node(cell["depth"], cell["morton"])
                if cell.get("state") == "solid":
                    node.solid = node
                return node
            differing_bits = (group[0][0] ^ group[-1][0]).bit_length()
            depth = max_depth - (differing_bits + 2) // 3
            child_shift = 3 * (max_depth - depth - 1)
            children = tuple(subtree(list(items)) for _, items in
                             groupby(group, key=lambda item: item[0] >> child_shift))
            solid = next((child.solid for child in children if child.solid is not None), None)
            return _Node(depth, group[0][0] >> (child_shift + 3), children, solid)

        self.root = subtree(records) if records else None

    def _local_cube(self, node):
        width = self.width / (1 << node.depth)
        indices = _decode_morton(node.morton, node.depth)
        corner = tuple(origin + i * width for origin, i in zip(self.origin, indices))
        return corner, width

    def geometry(self, node):
        if node not in self.bounds:
            corner, width = self._local_cube(node)
            self.bounds[node] = self.frame.bounds(corner, tuple(x + width for x in corner))
        return self.bounds[node]

    def oriented_box(self, node):
        if node not in self.boxes:
            self.boxes[node] = self.frame.cube(*self._local_cube(node))
        return self.boxes[node]
