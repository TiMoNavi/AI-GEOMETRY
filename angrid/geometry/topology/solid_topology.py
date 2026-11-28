"""Volume semantics for a single indexed, asset-local triangle mesh.

The caller may classify a cell by its centre only after ruling out all surface
intersections with that cell. Nested disjoint shells alternate material and void.
"""

from dataclasses import dataclass
from itertools import combinations

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

from ...core.errors import WorldError


_EPS = 256 * np.finfo(float).eps
DEFAULT_PAIR_BUDGET = 500_000


def _graph_labels(size, left, right):
    edges = coo_matrix((np.ones(len(left), dtype=np.int8), (left, right)), shape=(size, size))
    return connected_components(edges, directed=False)


def _shell_labels(faces):
    """Group through shared edges, including all owners of a nonmanifold edge."""
    starts = faces.ravel()
    ends = np.roll(faces, -1, axis=1).ravel()
    low, high = np.minimum(starts, ends), np.maximum(starts, ends)
    order = np.lexsort((high, low))
    a, b = order[:-1], order[1:]
    same_edge = (low[a] == low[b]) & (high[a] == high[b])
    a, b = a[same_edge], b[same_edge]
    count, labels = _graph_labels(len(faces), a // 3, b // 3)
    runs = np.flatnonzero(np.r_[True, ~same_edge])
    multiplicities = np.diff(np.r_[runs, len(order)])
    closed = np.ones(count, dtype=bool)
    closed[labels[order[runs[multiplicities != 2]] // 3]] = False
    consistent = closed.copy()
    consistent[labels[a[starts[a] == starts[b]] // 3]] = False

    # Every vertex of a closed 2-manifold has one cyclic fan. A pinched
    # vertex can have two even when every edge has exactly two incident faces.
    paired = consistent[labels[a // 3]]
    a, b = a[paired], b[paired]
    next_corner = lambda corners: (corners // 3) * 3 + (corners + 1) % 3
    _, fans = _graph_labels(starts.size, np.r_[a, next_corner(a)], np.r_[next_corner(b), b])
    indices = np.argsort(starts, kind="stable")
    p, q = indices[:-1], indices[1:]
    bad_fan = (starts[p] == starts[q]) & (fans[p] != fans[q])
    manifold = closed.copy()
    manifold[labels[p[bad_fan] // 3]] = False
    manifold[labels[q[bad_fan] // 3]] = False
    return labels, closed, consistent, manifold


def _winding(triangles, point, *, shell_count=1):
    vectors = triangles - point
    lengths = np.linalg.norm(vectors, axis=2)
    if not np.all(lengths > 0):
        return None
    a, b, c = (vectors / lengths[:, :, None]).transpose(1, 0, 2)
    numerator = np.einsum("ij,ij->i", a, np.cross(b, c))
    denominator = 1 + np.sum(a * b + b * c + c * a, axis=1)
    if np.any((np.abs(numerator) <= _EPS) & (denominator <= _EPS)):
        return None
    winding = np.arctan2(numerator, denominator).sum() / (2 * np.pi)
    if np.isfinite(winding):
        value = round(float(winding))
        if abs(value) <= shell_count and abs(winding - value) <= 1e-6:
            return value
    return None


def _radial_embedding(triangles, point):
    """Each regular ray hits once if oriented radial triangles all have the
    same strict sign and their total solid angle has degree one."""
    a, b, c = triangles.transpose(1, 0, 2)
    normals = np.cross(b - a, c - a)
    offsets = a - point
    signs = np.einsum("ij,ij->i", normals, offsets)
    guard = _EPS * np.linalg.norm(normals, axis=1) * np.linalg.norm(offsets, axis=1)
    if not (np.all(signs > guard) or np.all(signs < -guard)):
        return False
    return _winding(triangles, point) in (-1, 1)


def _disjoint_triangles(first, second):
    """Separating-axis certificate for a pair without a shared vertex."""
    a = first - first[0]
    b = second - first[0]
    ae, be = np.roll(a, -1, axis=0) - a, np.roll(b, -1, axis=0) - b
    an, bn = np.cross(ae[0], ae[1]), np.cross(be[0], be[1])
    axes = np.vstack((an, bn, np.cross(ae[:, None], be).reshape(-1, 3),
                      np.cross(ae, an), np.cross(be, bn)))
    pa, pb = a @ axes.T, b @ axes.T
    guard = (_EPS * max(np.max(np.abs(a)), np.max(np.abs(b))) * np.linalg.norm(axes, axis=1))
    return np.any((pa.max(axis=0) < pb.min(axis=0) - guard)
                  | (pb.max(axis=0) < pa.min(axis=0) - guard))


def _incident_only(first_ids, second_ids, first, second):
    shared = np.intersect1d(first_ids, second_ids)
    if not len(shared):
        return _disjoint_triangles(first, second)
    if len(shared) == 3:
        return False
    origin = first[first_ids == shared[0]][0]
    first_other = first[~np.isin(first_ids, shared)] - origin
    second_other = second[~np.isin(second_ids, shared)] - origin
    if len(shared) == 2:
        # Distinct planes meet only on the edge. In a common plane the
        # third vertices must be strictly on opposite sides of that edge.
        edge = first[first_ids == shared[1]][0] - origin
        normal_a, normal_b = np.cross(edge, first_other[0]), np.cross(edge, second_other[0])
        normal_a /= np.linalg.norm(normal_a)
        normal_b /= np.linalg.norm(normal_b)
        return np.linalg.norm(np.cross(normal_a, normal_b)) > _EPS or normal_a @ normal_b < -_EPS
    # The two triangular cones share only their apex iff their outgoing rays
    # are strictly separable by a plane through that vertex. A separating
    # direction is given by a closest vertex, edge or face of the convex hull
    # of these four signed unit rays (unless that hull contains the origin).
    rays = np.vstack((first_other, -second_other))
    rays /= np.linalg.norm(rays, axis=1)[:, None]
    axes = [*rays, *(rays[i] + rays[j] for i, j in combinations(range(4), 2))]
    axes.extend(np.cross(rays[j] - rays[i], rays[k] - rays[i])
                for i, j, k in combinations(range(4), 3))
    axes = np.asarray(axes)
    projections = axes @ rays.T
    guard = _EPS * np.linalg.norm(axes, axis=1)
    return np.any((projections.min(axis=1) > guard) | (projections.max(axis=1) < -guard))


@dataclass
class Shell:
    shell_id: int  # first face in normalized source order
    face_ids: np.ndarray
    triangles: np.ndarray
    bounds: np.ndarray
    closed: bool
    orientation: str
    radial: bool
    parent_shell_id: int | None = None
    nesting_depth: int | None = None


class SolidTopology:
    """Reuse a source mesh's shell topology across surface-free leaf queries."""

    def __init__(self, shells, reason):
        self.shells = tuple(shells)
        self.reason = reason

    @property
    def volume_classifiable(self):
        return self.reason is None

    @classmethod
    def from_mesh(cls, mesh, *, pair_budget=DEFAULT_PAIR_BUDGET):
        return cls._from_indexed_faces(np.asarray(mesh.vertices, dtype=float), np.asarray(mesh.faces), pair_budget)

    @classmethod
    def from_triangles(cls, triangles, *, pair_budget=DEFAULT_PAIR_BUDGET):
        """Recover shared indices from exactly equal vertices in a triangle soup."""
        coordinates = np.asarray(triangles, dtype=float)
        if coordinates.ndim != 3 or coordinates.shape[1:] != (3, 3):
            raise WorldError("solid topology requires three 3D vertices per triangle")
        vertices, indices = np.unique(coordinates.reshape(-1, 3), axis=0, return_inverse=True)
        return cls._from_indexed_faces(vertices, indices.reshape(-1, 3), pair_budget)

    @classmethod
    def _from_indexed_faces(cls, vertices, faces, pair_budget):
        if type(pair_budget) is not int or pair_budget < 0:
            raise WorldError("pair_budget must be a non-negative integer")
        if (vertices.ndim != 2 or vertices.shape[1] != 3 or not np.isfinite(vertices).all()
                or faces.ndim != 2 or faces.shape[1] != 3 or not len(faces)
                or faces.dtype.kind not in "iu" or faces.min() < 0 or faces.max() >= len(vertices)):
            raise WorldError("solid topology requires finite vertices and indexed triangle faces")
        labels, closed, consistent, manifold = _shell_labels(faces)
        groups = np.argsort(labels, kind="stable")
        groups = np.split(groups, np.cumsum(np.bincount(labels))[:-1])
        shells = []
        reason = None
        triangles = vertices[faces]
        for label, ids in enumerate(groups):
            local = triangles[ids]
            a, b, c = local.transpose(1, 0, 2)
            normals = np.cross(b - a, c - a)
            area = np.linalg.norm(normals, axis=1)
            degenerate = np.any(area <= _EPS * np.linalg.norm(b-a, axis=1) * np.linalg.norm(c-a, axis=1))
            bounds = np.array([local.min(axis=(0, 1)), local.max(axis=(0, 1))])
            center = bounds.mean(axis=0)
            volume_terms = np.einsum("ij,ij->i", a - center, normals)
            volume6 = volume_terms.sum()
            orientation = "unknown"
            if not closed[label]:
                reason = reason or "open_or_nonmanifold_edges"
            elif not consistent[label]:
                reason = reason or "inconsistent_winding"
            elif not manifold[label]:
                reason = reason or "nonmanifold_vertex"
            elif degenerate or abs(volume6) <= _EPS * np.abs(volume_terms).sum():
                reason = reason or "degenerate_shell"
            else:
                orientation = "outward" if volume6 > 0 else "inward"
            radial = orientation != "unknown" and _radial_embedding(local, center)
            shells.append(Shell(int(ids[0]), ids, local, bounds, bool(closed[label]), orientation, radial))
        topology = cls(shells, reason)
        if reason is None:
            topology.reason = topology._verify_separation(triangles, faces, labels, pair_budget)
        if topology.volume_classifiable:
            topology.reason = topology._build_nesting()
        return topology

    def _verify_separation(self, triangles, faces, labels, budget):
        # A purely nested or disjoint arrangement is required for alternating
        # solid/void semantics. Boundary touches between shells are ambiguous.
        if len(self.shells) * (len(self.shells) - 1) // 2 > budget:
            return "shell_pair_budget"
        needs_check = set()
        for i, first in enumerate(self.shells):
            if not first.radial:
                needs_check.add((i, i))
            for j in range(i):
                second = self.shells[j]
                if np.all(first.bounds[0] <= second.bounds[1]) and np.all(second.bounds[0] <= first.bounds[1]):
                    needs_check.add((j, i))
        if not needs_check:
            return None
        bounds_min, bounds_max = triangles.min(axis=1), triangles.max(axis=1)
        axis = np.argmax(bounds_min.max(axis=0) - bounds_min.min(axis=0))
        order = np.argsort(bounds_min[:, axis], kind="stable")
        lower = bounds_min[order, axis]
        ends = np.searchsorted(lower, bounds_max[order, axis], side="right")
        broad_budget = max(1, 64 * budget)
        for i, fid in enumerate(order):
            possible = order[i + 1:ends[i]]
            broad_budget -= len(possible)
            if broad_budget < 0:
                return "triangle_pair_budget"
            overlap = np.all(bounds_min[possible] <= bounds_max[fid], axis=1)
            overlap &= np.all(bounds_min[fid] <= bounds_max[possible], axis=1)
            left = labels[fid]
            for other in possible[overlap]:
                right = labels[other]
                if (min(left, right), max(left, right)) not in needs_check:
                    continue
                budget -= 1
                if budget < 0:
                    return "triangle_pair_budget"
                if left == right:
                    separated = _incident_only(faces[fid], faces[other], triangles[fid], triangles[other])
                else:
                    separated = _disjoint_triangles(triangles[fid], triangles[other])
                if not separated:
                    return "intersecting_or_unresolved_surfaces"
        return None

    def _build_nesting(self):
        for shell in self.shells:
            containers = []
            for other in self.shells:
                if (other is shell or np.any(shell.bounds[0] < other.bounds[0])
                        or np.any(shell.bounds[1] > other.bounds[1])):
                    continue
                # Embedding and mutual separation have been checked. The entire
                # connected shell is therefore on the same side as this vertex.
                side = _winding(other.triangles, shell.triangles[0, 0])
                if side is None:
                    return "ambiguous_shell_nesting"
                if side:
                    containers.append(other)
            shell.nesting_depth = len(containers)
            if containers:
                shell.parent_shell_id = min(containers, key=lambda s: np.prod(s.bounds[1] - s.bounds[0])).shell_id
        return None

    def classify_clear_point(self, point):
        """Classify a point for which the caller has excluded a surface hit."""
        point = np.asarray(point, dtype=float)
        if point.shape != (3,) or not np.isfinite(point).all():
            raise WorldError("the query point must have three finite coordinates")
        if not self.volume_classifiable:
            return "unknown"
        inside = 0
        for shell in self.shells:
            if np.any(point < shell.bounds[0]) or np.any(point > shell.bounds[1]):
                continue
            side = _winding(shell.triangles, point)
            if side is None:
                return "unknown"
            inside += abs(side)
        return "solid" if inside % 2 else "empty"

    def summary(self):
        """Bounded JSON metadata. Shell ids also address the normalized source faces."""
        return {
            "method": "nested_shell_even_odd_v1",
            "volume_classifiable": self.volume_classifiable,
            "reason": self.reason,
            "shell_count": len(self.shells),
            "shells_truncated": len(self.shells) > 64,
            "shells": [
                {"shell_id": shell.shell_id, "face_count": len(shell.face_ids), "closed": shell.closed,
                 "orientation": shell.orientation, "radial_embedding_certified": shell.radial,
                 "parent_shell_id": shell.parent_shell_id if self.volume_classifiable else None,
                 "nesting_depth": shell.nesting_depth if self.volume_classifiable else None}
                for shell in self.shells[:64]
            ],
        }
