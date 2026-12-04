"""Optional six-byte, cell-relative bounds for clipped *surface* fragments."""

from dataclasses import dataclass
from fractions import Fraction
from math import ceil, floor


def clip_polygon(vertices, axis, plane, keep_above):
    """Clip a closed convex polygon against an inclusive axis-aligned halfspace."""
    if not vertices:
        return []
    result = []
    prev = vertices[-1]
    prev_in = prev[axis] >= plane if keep_above else prev[axis] <= plane
    for cur in vertices:
        cur_in = cur[axis] >= plane if keep_above else cur[axis] <= plane
        if cur_in != prev_in:
            weight = (plane - prev[axis]) / (cur[axis] - prev[axis])
            result.append(tuple(a + weight * (b - a) for a, b in zip(prev, cur)))
        if cur_in:
            result.append(cur)
        prev, prev_in = cur, cur_in
    return result


@dataclass(frozen=True)
class SurfaceExtent:
    # None denotes missing coverage. b"" is a verified empty surface intersection.
    codes: bytes | None

    def excludes_axis_plane(self, box, axis, position):
        if self.codes is None:
            return False
        if not self.codes:
            return True
        low, high = (Fraction(v[axis]) for v in box)
        code = 255 * (Fraction(position) - low) / (high - low)
        return code < self.codes[2 * axis] or code > self.codes[2 * axis + 1]


def build_extent(box, candidate_triangles, *, complete):
    """Caller must establish that the triangle list covers the entire closed box."""
    if not complete:
        return SurfaceExtent(None)
    lo, hi = [tuple(map(Fraction, corner)) for corner in box]
    if any(a >= b for a, b in zip(lo, hi)):
        raise ValueError("box must have positive extent on every axis")
    samples = []
    for triangle in candidate_triangles:
        polygon = [tuple(map(Fraction, vertex)) for vertex in triangle]
        for axis in range(3):
            polygon = clip_polygon(polygon, axis, lo[axis], True)
            polygon = clip_polygon(polygon, axis, hi[axis], False)
        samples.extend(polygon)
    codes = []
    if samples:
        for axis in range(3):
            unit = (hi[axis] - lo[axis]) / 255
            values = [(p[axis] - lo[axis]) / unit for p in samples]
            codes.extend([floor(min(values)), ceil(max(values))])
    return SurfaceExtent(bytes(codes))
