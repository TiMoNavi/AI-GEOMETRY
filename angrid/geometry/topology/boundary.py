"""Extract boundary edges and closed vertex rings from indexed triangle surfaces."""

from collections import defaultdict

import numpy as np

from ...core.errors import WorldError


def boundary_edges(faces):
    """Extract unpaired directed edges and reject multiply covered edges."""
    faces = np.asarray(faces)
    edges = np.vstack((faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]))
    _, first, counts = np.unique(np.sort(edges, axis=1), axis=0, return_index=True, return_counts=True)
    if np.any(counts > 2):
        raise WorldError("clipped surface has nonmanifold edges")
    return {tuple(edge) for edge in edges[first[counts == 1]]}


def boundary_rings(boundary):
    """Return closed vertex rings ordered by their lowest vertex index."""
    adjacent = defaultdict(set)
    for a, b in boundary:
        adjacent[a].add(b)
        adjacent[b].add(a)
    if not adjacent or any(len(nbrs) != 2 for nbrs in adjacent.values()):
        raise WorldError("the plane intersection must form simple closed contours")
    remaining = set(adjacent)
    rings = []
    while remaining:
        start = min(remaining)
        loop = [start]
        prev, current = start, min(adjacent[start])
        while current != start:
            remaining.remove(current)
            loop.append(current)
            prev, current = current, next(v for v in adjacent[current] if v != prev)
        remaining.remove(start)
        rings.append(loop)
    return rings


def recorded_contours(vertices, rings, limit=8192):
    """Keep complete measured rings within the call visualization's vertex budget."""
    contours = []
    for ring in rings:
        if len(ring) <= limit:
            contours.append(vertices[ring].tolist())
            limit -= len(ring)
    return contours
