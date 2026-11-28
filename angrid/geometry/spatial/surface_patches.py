"""Intersect source triangles with closed leaf boxes in asset-local coordinates.

The predicates and clipping constructions use the exact rational values of the
input binary64 coordinates. Vertices and source unit normals are rounded back
to binary64 for output. This describes the transformed mesh supplied by the
caller, with no accuracy assumption about the surface the mesh approximates.
"""

from fractions import Fraction
from itertools import zip_longest
from math import hypot, isfinite
from numbers import Integral, Real

from ...core.errors import WorldError


def _point(value):
    try:
        coords = tuple(value)
        if len(coords) == 3 and all(isinstance(c, Real) and not isinstance(c, bool) for c in coords):
            point = tuple(float(c) for c in coords)
            if all(isfinite(c) for c in point):
                return point
    except (TypeError, OverflowError):
        pass
    raise WorldError("expected three finite binary64 coordinates")


def _box(lower, upper):
    lower, upper = _point(lower), _point(upper)
    if any(lo >= hi for lo, hi in zip(lower, upper)):
        raise WorldError("leaf box must have positive width on every axis")
    return lower, upper


def _cross(p, q, r):
    ax, ay, az = (b - a for a, b in zip(p, q))
    bx, by, bz = (b - a for a, b in zip(p, r))
    return ay * bz - az * by, az * bx - ax * bz, ax * by - ay * bx


def _clip_plane(polygon, axis, plane, keep_above):
    result = []
    previous = polygon[-1]
    for point in polygon:
        a, b = previous[axis] - plane, point[axis] - plane
        if (a < 0 < b) or (b < 0 < a):
            t = a / (a - b)
            result.append(tuple(x + t * (y - x) for x, y in zip(previous, point)))
        if (b >= 0 if keep_above else b <= 0):
            result.append(point)
        previous = point
    # A segment or a degenerate input can visit the same intersection twice.
    return list(dict.fromkeys(result))


def _contact_vertices(polygon):
    if len(polygon) == 1:
        return 0, polygon
    # Remove straight-line intermediate vertices from the convex clipped loop.
    corners = [p for i, p in enumerate(polygon)
               if any(_cross(polygon[i - 1], p, polygon[(i + 1) % len(polygon)]))]
    if not corners:
        return 1, [min(polygon), max(polygon)]
    first = corners.index(min(corners))
    return 2, corners[first:] + corners[:first]


def _clip_triangle(triangle, lower, upper):
    try:
        triangle = tuple(_point(vertex) for vertex in triangle)
    except TypeError as exc:
        raise WorldError("expected a triangle with three vertices") from exc
    if len(triangle) != 3:
        raise WorldError("expected a triangle with three vertices")

    # Comparisons use the original coordinates. Tangency on a slab is included.
    planes = []
    for axis, (lo, hi) in enumerate(zip(lower, upper)):
        values = [p[axis] for p in triangle]
        smallest, largest = min(values), max(values)
        if largest < lo or hi < smallest:
            return None
        if smallest < lo:
            planes.append((axis, Fraction(lo), True))
        if largest > hi:
            planes.append((axis, Fraction(hi), False))

    points = [tuple(Fraction(c) for c in p) for p in triangle]
    polygon = list(dict.fromkeys(points))
    for axis, plane, keep_above in planes:
        polygon = _clip_plane(polygon, axis, plane, keep_above)
        if not polygon:
            return None

    dimension, vertices = _contact_vertices(polygon)
    cross = _cross(*points)
    scale = max(abs(c) for c in cross)
    normal = None
    if scale:
        # Scaling before float conversion avoids overflow/underflow in the norm.
        scaled = [float(c / scale) for c in cross]
        length = hypot(*scaled)
        normal = [c / length for c in scaled]
    return {
        "vertices_m": [[float(c) for c in p] for p in vertices],
        "dimension": dimension,
        "normal": normal,
        "source_degenerate": not bool(scale),
    }


def clip_triangle_to_box(triangle, lower, upper):
    """Return None or a point (0), segment (1), or convex wound polygon (2).

    'normal' is the source triangle unit normal, including for point or edge
    contacts. A degenerate source has no normal. Segment endpoints are sorted
    and a surface loop starts at its lexicographically smallest vertex.
    """
    return _clip_triangle(triangle, *_box(lower, upper))


def clip_surface_patches(face_ids, triangles, lower, upper):
    """Clip parallel sequences of unique source IDs and asset-local triangles.

    The result contains one entry per intersecting input face, ordered by ID.
    Coincident patches belonging to different source faces retain both IDs.
    """
    lower, upper = _box(lower, upper)
    patches = []
    seen = set()
    missing = object()
    try:
        pairs = zip_longest(face_ids, triangles, fillvalue=missing)
    except TypeError as exc:
        raise WorldError("expected parallel face IDs and triangles") from exc
    for face_id, triangle in pairs:
        if face_id is missing or triangle is missing:
            raise WorldError("expected an equal number of face IDs and triangles")
        if isinstance(face_id, bool) or not isinstance(face_id, Integral) or face_id < 0:
            raise WorldError("source face ID must be a nonnegative integer")
        if face_id in seen:
            raise WorldError("source face IDs must be unique")
        seen.add(face_id)
        patch = _clip_triangle(triangle, lower, upper)
        if patch is not None:
            patches.append({"face_id": int(face_id), **patch})
    return sorted(patches, key=lambda entry: entry["face_id"])
