"""Build solid octree leaves from face-connected runs of surface-free cells."""

from bisect import bisect_right
from collections import defaultdict
from operator import itemgetter

import numpy as np
from scipy.cluster.hierarchy import DisjointSet

from ...core.errors import WorldError
from ...core.geometry_reads import current_geometry_reads
from ..assets.voxel_assets import _decode_morton


def _join_overlapping_runs(current, neighbor, components):
    """Two runs in adjacent rows share a face where their half-open intervals overlap."""
    i = j = 0
    while i < len(current) and j < len(neighbor):
        start, end, index = current[i]
        other_start, other_end, other_index = neighbor[j]
        if start < other_end and other_start < end:
            components.merge(index, other_index)
        if end <= other_end:
            i += 1
        if other_end <= end:
            j += 1


def _clear_runs(boundary, minimum, dims, axes):
    u, v, w = axes
    obstacles = defaultdict(list)
    for cell in boundary:
        obstacles[cell[u] - minimum[u], cell[v] - minimum[v]].append(cell[w] - minimum[w])

    rows, samples = {}, []
    components = DisjointSet()
    for i in range(dims[u]):
        for j in range(dims[v]):
            row = []
            start = 0
            blocked = obstacles.pop((i, j), [])
            blocked.sort()
            blocked.append(dims[w])
            for stop in blocked:
                if start < stop:
                    coord = [0, 0, 0]
                    coord[u], coord[v], coord[w] = i, j, start
                    index = len(samples)
                    samples.append(tuple(coord))
                    components.add(index)
                    row.append((start, stop, index))
                start = stop + 1
            if row:
                _join_overlapping_runs(row, rows.get((i - 1, j), ()), components)
                _join_overlapping_runs(row, rows.get((i, j - 1), ()), components)
                rows[i, j] = row
    return rows, components, samples


def fill_closed_interior(tree, boundary, centers_origin, pitch, topology, part_id, remaining_voxels):
    """Classify row runs once per component and emit maximal solid leaves into a boundary-only tree."""
    dims = tree["dimensions_cells"]
    minimum = tuple(min(cell[axis] for cell in boundary) for axis in range(3))
    # Use the longest dimension for each run, including for thin and rotated parts.
    w = max(range(3), key=dims.__getitem__)
    u, v = [axis for axis in range(3) if axis != w]
    rows, components, samples = _clear_runs(boundary, minimum, dims, (u, v, w))
    reads = current_geometry_reads.get()
    if reads is not None:
        reads.import_clear_runs += len(samples)
    # Retain the lexicographically first clear cell used by the dense component classifier.
    roots = [components[index] for index in range(len(samples))]
    first = {}
    for root, point in zip(roots, samples):
        if root not in first or point < first[root]:
            first[root] = point
    inside = set()
    base = np.asarray(minimum)
    for root, point in first.items():
        classification = topology.classify_clear_point(centers_origin + (base + point) * pitch)
        if classification == "unknown":
            return False
        if classification == "solid":
            inside.add(root)

    solids = {key: [(lo, hi) for lo, hi, index in row if roots[index] in inside]
              for key, row in rows.items()}
    solid_count = sum(hi - lo for row in solids.values() for lo, hi in row)
    if len(boundary) + solid_count > remaining_voxels:
        raise WorldError(f"{part_id}: occupied voxel count exceeds the voxel budget")

    # Every missing child of the boundary skeleton is disjoint from all surfaces.
    # A single run lookup then classifies every finest cell covered by that child.
    leaves = []
    if solid_count:
        for branch in tree["nodes"]:
            if "child_mask" not in branch or branch["child_mask"] == 255:
                continue
            depth = branch["depth"] + 1
            width = 1 << (tree["max_depth"] - depth)
            parent = _decode_morton(branch["morton"], depth - 1)
            low = [p * (2 * width) for p in parent]
            for octant in range(8):
                if branch["child_mask"] & (1 << octant):
                    continue
                key = (low[u] + ((octant >> u) & 1) * width, low[v] + ((octant >> v) & 1) * width)
                pos = low[w] + ((octant >> w) & 1) * width
                row = solids.get(key, ())
                index = bisect_right(row, pos, key=itemgetter(0)) - 1
                if index >= 0 and pos < row[index][1]:
                    branch["child_mask"] |= 1 << octant
                    leaves.append({"depth": depth, "morton": branch["morton"] * 8 + octant, "state": "solid"})
    tree["nodes"].extend(leaves)
    tree["nodes"].sort(key=itemgetter("depth", "morton"))
    tree.update(default_leaf_state="empty", solid_cells=solid_count, occupied_cells=len(boundary) + solid_count)
    if reads is not None:
        reads.import_solid_runs += sum(map(len, solids.values()))
        reads.import_solid_leaves += len(leaves)
    return True
