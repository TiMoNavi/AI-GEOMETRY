"""Shared best-first traversal of immutable, part-local octrees."""

import heapq
from functools import partial
from itertools import count

from ...core.errors import SurfaceIndexUnavailable


class Frontier:
    """Keep candidates in increasing bound order, including equal, unorderable pairs."""

    def __init__(self):
        self._heap = []
        self._order = count()

    def push(self, lower_bound, candidate):
        heapq.heappush(self._heap, (lower_bound, next(self._order), candidate))

    def pop(self):
        lower, _, candidate = heapq.heappop(self._heap)
        return lower, candidate

    def peek(self):
        lower, _, candidate = self._heap[0]
        return lower, candidate

    @property
    def lower_bound(self):
        return self._heap[0][0]

    def __len__(self):
        return len(self._heap)


def classify_threshold(lower, upper, threshold):
    """Whether the minimum is at least threshold, given enclosing bounds."""
    if lower >= threshold:
        return True
    if upper is not None and upper < threshold:
        return False
    return None


class IndexedAsset(dict):
    """Immutable asset headers and a point lookup into the project's SQLite index."""

    def __init__(self, metadata, read_node, read_surface_faces=None, read_surface_bvh=None, read_section_bvh=None):
        super().__init__(metadata)
        self.read_node = read_node
        self._surface_reader = read_surface_faces
        self._bvh_reader = read_surface_bvh
        self._section_bvh_reader = read_section_bvh

    def read_section_bvh(self, part_id, plane_key):
        return self._section_bvh_reader(part_id, plane_key) if self._section_bvh_reader else None

    def read_surface_bvh(self, part_id):
        """Return an optional local index over the same source face IDs."""
        return self._bvh_reader(part_id) if self._bvh_reader is not None else None

    def read_surface_faces(self, part_id, face_ids=None):
        if self._surface_reader is None:
            raise SurfaceIndexUnavailable("stored surface face index is unavailable")
        return self._surface_reader(part_id, face_ids)


def _manifest_node(nodes, depth, morton):
    # Native assets store nodes sorted by (depth, morton). Older hand-authored
    # manifests can be out of order, and the format accepts them.
    target = (depth, morton)
    start, end = 0, len(nodes)
    while start < end:
        middle = (start + end) // 2
        node = nodes[middle]
        key = (node["depth"], node["morton"])
        if key == target:
            return node
        if key < target:
            start = middle + 1
        else:
            end = middle
    return next((n for n in nodes if (n["depth"], n["morton"]) == target), None)


def octree_parts(asset, part_id=None):
    """Yield part addresses and readers. Callers follow only explicit child-mask bits."""
    for part in asset["parts"]:
        name = part["part_id"]
        if part_id is not None and part_id != name:
            continue
        tree = part["octree"]
        if isinstance(asset, IndexedAsset):
            read = partial(asset.read_node, name)
        else:
            read = partial(_manifest_node, tree["nodes"])
        yield name, tree, read
