"""Exact intersection of closed triangles in reconstructed world coordinates."""

from .geometry_point import _dot, _subtract
from .surface_clearance import _along, _cross, _edges, _triangle_pair


def normal(triangle):
    return _cross(_subtract(triangle[1], triangle[0]), _subtract(triangle[2], triangle[0]))


def face_sides(triangle, n, point):
    return [_dot(n, _cross(_subtract(b, a), _subtract(point, a))) for a, b in _edges(triangle)]


def _clip(points, values, *, plane=False):
    """Clip an ordered convex polygon, segment or point to a halfspace or plane."""
    clipped = []
    for i, (a, va) in enumerate(zip(points, values)):
        b, vb = points[(i + 1) % len(points)], values[(i + 1) % len(points)]
        if va == 0 or (va > 0 and not plane):
            clipped.append(a)
        if va * vb < 0:
            clipped.append(_along(a, _subtract(b, a), va / (va - vb)))
    return list(dict.fromkeys(clipped))


def _segment_contact(first, second):
    a, b = min(first), max(first)
    c, d = min(second), max(second)
    ab = _subtract(b, a)
    if any(ab) and not any(_cross(ab, _subtract(c, a))) and not any(_cross(ab, _subtract(d, a))):
        lo, hi = max(a, c), min(b, d)
        return [lo, hi] if lo < hi else [lo] if lo == hi else []
    squared, witness, _ = _triangle_pair(first, second)
    return [witness] if squared == 0 else []


def triangle_contact(first, second):
    """Return dimension, intersection vertices and a strict transverse crossing flag."""
    if any(max(p[i] for p in first) < min(p[i] for p in second)
           or max(p[i] for p in second) < min(p[i] for p in first) for i in range(3)):
        return -1, [], False
    n, m = normal(first), normal(second)
    if not any(m):
        first, second, n, m = second, first, m, n
    if any(m):
        heights = [_dot(m, _subtract(p, second[0])) for p in first]
        points = _clip(first, heights, plane=True)
        for a, b in _edges(second):
            side = _cross(m, _subtract(b, a))
            points = _clip(points, [_dot(side, _subtract(p, a)) for p in points])
    else:
        points = _segment_contact(first, second)
    if len(points) < 2:
        return len(points) - 1, points, False
    a, b = min(points), max(points)
    if any(any(_cross(_subtract(b, a), _subtract(p, a))) for p in points):
        return 2, points, False
    mid = tuple((x + y) / 2 for x, y in zip(a, b))
    crossing = (any(_cross(n, m)) and min(face_sides(first, n, mid)) > 0
                and min(face_sides(second, m, mid)) > 0)
    return 1, [a, b], crossing
