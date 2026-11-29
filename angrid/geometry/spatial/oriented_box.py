"""Exact convex queries on the boxes defined by the stored pose coefficients."""

from fractions import Fraction
from functools import cached_property
from itertools import combinations
from math import ulp

from ...core.rotation import IDENTITY, inverse_axes, is_lattice_rotation, rotate_bounds, rotate_vector


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def _sub(a, b):
    return tuple(x - y for x, y in zip(a, b))


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def occupied_world_bounds(frame, tree, box):
    """Round the stored grid extrema outward before an exact pose transform."""
    low, high = [], []
    for origin, a, b in zip(tree["origin_m"], box["min"], box["max"]):
        # Each endpoint was rounded when adding the grid origin to index * pitch.
        scale = max(abs(origin), tree["root_size_m"], abs(a), abs(b))
        pad = 4 * Fraction(ulp(scale))
        low.append(Fraction(a) - pad)
        high.append(Fraction(b) + pad)
    return frame.bounds(low, high)


class BoxFrame:
    """Keep pose arithmetic exact even when rotation coefficients are binary floats."""

    def __init__(self, entity):
        axes = entity.get("rotation_axes", IDENTITY)
        self.aligned = is_lattice_rotation(axes)
        self.axes = axes if self.aligned else tuple(tuple(map(Fraction, row)) for row in axes)
        self.shift = tuple(map(Fraction, entity["translation_m"]))
        self._edges_by_width = {}

    def point(self, local):
        delta = rotate_vector(self.axes, tuple(map(Fraction, local)))
        return tuple(x + s for x, s in zip(delta, self.shift))

    @cached_property
    def _inverse(self):
        if self.aligned:
            return inverse_axes(self.axes)
        # Invert the stored binary coefficients. Their transpose and inverse
        # can differ at the scale of an inclusive distance threshold.
        a, b, c = zip(*self.axes)
        cofactors = _cross(b, c), _cross(c, a), _cross(a, b)
        determinant = _dot(a, cofactors[0])
        return tuple(tuple(x / determinant for x in row) for row in cofactors)

    def local_point(self, point):
        return rotate_vector(self._inverse, _sub(tuple(map(Fraction, point)), self.shift))

    def bounds(self, low, high):
        limits = rotate_bounds(self.axes, tuple(map(Fraction, low)), tuple(map(Fraction, high)))
        return tuple(tuple(x + s for x, s in zip(row, self.shift)) for row in limits)

    def cube(self, corner, width):
        if width not in self._edges_by_width:
            length = Fraction(width)
            self._edges_by_width[width] = tuple(
                rotate_vector(self.axes, tuple(length if i == j else 0 for i in range(3)))
                for j in range(3)
            )
        return OrientedBox(self.point(corner), self._edges_by_width[width])


def cube_bounds(size, entity):
    """Compute physical corners from the exact input parameters before rounding for JSON."""
    if "rotation_axes" in entity:
        lower = tuple(size * cell for cell in entity["local_cell"])
        return BoxFrame(entity).bounds(lower, tuple(value + size for value in lower))
    lower = tuple(size * cell + Fraction(translation)
                  for cell, translation in zip(entity["local_cell"], entity["translation_m"]))
    return lower, tuple(value + size for value in lower)


def oriented_cube(size, entity):
    axes = entity.get("rotation_axes", IDENTITY)
    if is_lattice_rotation(axes):
        return None
    return BoxFrame(entity).cube(tuple(size * i for i in entity["local_cell"]), size)


class OrientedBox:
    def __init__(self, origin, edges):
        self.origin = origin
        self.edges = edges

    @classmethod
    def from_bounds(cls, bounds):
        low, high = bounds
        return cls(low, tuple(tuple(high[i] - low[i] if i == j else 0 for i in range(3)) for j in range(3)))

    @cached_property
    def normals(self):
        a, b, c = self.edges
        return _cross(b, c), _cross(c, a), _cross(a, b)

    def support(self, direction):
        edges = [edge for edge in self.edges if _dot(edge, direction) > 0]
        return tuple(map(sum, zip(self.origin, *edges)))

    def point_side(self, point):
        """Return side and squared distance to the nearest face plane for an interior point."""
        relative = _sub(point, self.origin)
        distances = []
        for n, edge in zip(self.normals, self.edges):
            front = _dot(n, relative)
            depth = min(front, _dot(n, edge) - front)
            if depth < 0:
                return "outside", None
            distances.append(depth * depth / _dot(n, n))
        squared = min(distances)
        return ("inside" if squared else "surface"), squared

    def interiors_overlap(self, other):
        """Separating axis test, including edge-edge support planes."""
        directions = (*self.normals, *other.normals, *(_cross(a, b) for a in self.edges for b in other.edges))
        for axis in directions:
            if not any(axis):
                continue
            negative = tuple(-v for v in axis)
            if (_dot(axis, _sub(self.support(axis), other.support(negative))) <= 0
                    or _dot(axis, _sub(other.support(axis), self.support(negative))) <= 0):
                return False
        return True


def _origin_projection(points):
    """Barycentric coordinates of the origin's projection onto an affine simplex."""
    first, *others = points
    edges = [_sub(point, first) for point in others]
    target = tuple(-x for x in first)
    if not edges:
        return (1,)
    a = edges[0]
    aa = _dot(a, a)
    if len(edges) == 1:
        weights = [_dot(target, a) / aa] if aa else None
    elif len(edges) == 2:
        b = edges[1]
        ab, bb = _dot(a, b), _dot(b, b)
        at, bt = _dot(a, target), _dot(b, target)
        determinant = aa * bb - ab * ab
        weights = [(at * bb - bt * ab) / determinant, (bt * aa - at * ab) / determinant] if determinant else None
    else:
        b, c = edges[1:]
        normals = _cross(b, c), _cross(c, a), _cross(a, b)
        determinant = _dot(a, normals[0])
        weights = [_dot(target, n) / determinant for n in normals] if determinant else None
    if weights is not None and min(weights) > 0 and sum(weights) < 1:
        return (1 - sum(weights), *weights)
    return None


def _weighted(points, weights):
    return tuple(sum(x * w for x, w in zip(axis, weights)) for axis in zip(*points))


def _closest_simplex(vertices):
    best = None
    for size in range(1, len(vertices) + 1):
        for simplex in combinations(vertices, size):
            points = [v[0] for v in simplex]
            weights = _origin_projection(points)
            if weights is None:
                continue
            point = _weighted(points, weights)
            squared = _dot(point, point)
            if best is None or squared < best[0]:
                best = squared, point, simplex, weights
            if squared == 0:
                return best
    return best


def closest_pair(first, second):
    """GJK distance and attainable witnesses for two boxes, or a box and a point.

    Every support vertex remembers its two original points. An exact supporting
    plane certificate terminates the search on the finite Minkowski difference.
    """
    support_b = second.support if isinstance(second, OrientedBox) else lambda direction: second

    def support(direction):
        a = first.support(direction)
        b = support_b(tuple(-x for x in direction))
        return _sub(a, b), a, b

    simplex = (support((1, 0, 0)),)
    while True:
        squared, closest, simplex, weights = _closest_simplex(simplex)
        if squared:
            candidate = support(tuple(-x for x in closest))
            if _dot(closest, candidate[0]) < squared:
                simplex = (*simplex, candidate)
                continue
        return squared, _weighted([v[1] for v in simplex], weights), _weighted([v[2] for v in simplex], weights)
