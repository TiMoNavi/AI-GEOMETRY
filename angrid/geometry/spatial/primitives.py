"""Exact low-level vector, triangle and axis-aligned box operations."""

from fractions import Fraction


def _subtract(left, right):
    return tuple(a - b for a, b in zip(left, right))


def _dot(left, right):
    return sum(a * b for a, b in zip(left, right))


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0])


def _along(origin, direction, t):
    return tuple(x + y * t for x, y in zip(origin, direction))


def _edges(triangle):
    return zip(triangle, triangle[1:] + triangle[:1])


def _closest_triangle(point, vertices):
    # Exact arithmetic on reconstructed mesh coordinates makes an inclusive
    # threshold reproducible, even when its nearest point lies on a shared edge.
    a, b, c = [tuple(map(Fraction, vertex)) for vertex in vertices]
    ab, ac, ap = _subtract(b, a), _subtract(c, a), _subtract(point, a)
    aa, bb, cross = _dot(ab, ab), _dot(ac, ac), _dot(ab, ac)
    determinant = aa * bb - cross ** 2
    if determinant > 0:
        u = (_dot(ap, ab) * bb - _dot(ap, ac) * cross) / determinant
        v = (_dot(ap, ac) * aa - _dot(ap, ab) * cross) / determinant
        if u >= 0 and v >= 0 and u + v <= 1:
            closest = tuple(x + u * y + v * z for x, y, z in zip(a, ab, ac))
            offset = _subtract(point, closest)
            return _dot(offset, offset), closest

    candidates = []
    for first, second in ((a, b), (b, c), (c, a)):
        edge = _subtract(second, first)
        length_sq = _dot(edge, edge)
        t = max(0, min(1, _dot(_subtract(point, first), edge) / length_sq)) if length_sq else 0
        closest = tuple(x + t * y for x, y in zip(first, edge))
        offset = _subtract(point, closest)
        candidates.append((_dot(offset, offset), closest))
    return min(candidates)


def _pierce(a, b, triangle):
    normal = _cross(_subtract(triangle[1], triangle[0]), _subtract(triangle[2], triangle[0]))
    direction = _subtract(b, a)
    denom = _dot(normal, direction)
    if denom:
        t = _dot(normal, _subtract(triangle[0], a)) / denom
        if 0 <= t <= 1:
            point = _along(a, direction, t)
            if all(_dot(normal, _cross(_subtract(y, x), _subtract(point, x))) >= 0
                   for x, y in _edges(triangle)):
                return point
    return None


def _triangle_pair(first, second):
    """Return exact squared distance and closest points for reconstructed binary coordinates."""
    for triangle, other in ((first, second), (second, first)):
        for a, b in _edges(triangle):
            point = _pierce(a, b, other)
            if point is not None:
                return Fraction(0), point, point
    candidates = []
    for point in first:
        squared, closest = _closest_triangle(point, second)
        candidates.append((squared, point, closest))
    for point in second:
        squared, closest = _closest_triangle(point, first)
        candidates.append((squared, closest, point))
    # Endpoints against faces cover edge endpoints, parallel segments and collapsed
    # triangles. Only interior closest points of two nonparallel edges remain.
    for a, b in _edges(first):
        u = _subtract(b, a)
        uu = _dot(u, u)
        for c, d in _edges(second):
            v, w = _subtract(d, c), _subtract(a, c)
            vv, uv = _dot(v, v), _dot(u, v)
            det = uu * vv - uv * uv
            if det:
                uw, vw = _dot(u, w), _dot(v, w)
                s, t = (uv * vw - vv * uw) / det, (uu * vw - uv * uw) / det
                if 0 <= s <= 1 and 0 <= t <= 1:
                    point_a, point_b = _along(a, u, s), _along(c, v, t)
                    delta = _subtract(point_a, point_b)
                    candidates.append((_dot(delta, delta), point_a, point_b))
    return min(candidates)


def _distance_squared(first, second):
    offsets = tuple(max(Fraction(0), a_low - b_high, b_low - a_high)
                    for a_low, a_high, b_low, b_high in zip(
                        first[0], first[1], second[0], second[1]))
    return sum(offset * offset for offset in offsets)


def _box_extent(bounds):
    return max(bounds[1][axis] - bounds[0][axis] for axis in range(3))
