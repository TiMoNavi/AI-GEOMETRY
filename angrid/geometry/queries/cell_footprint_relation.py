"""Compare the material and possible footprint unions of two posed cell selections."""

from fractions import Fraction
from itertools import groupby
import math

from ...core.errors import WorldError
from .cell_projection import project_material_rectangles, projection_frame
from .cell_slice import _outward


class _Coverage:
    """Union lengths in A, in B and in both over a compressed set of Y endpoints."""

    def __init__(self, ys):
        self.ys = ys
        size = 4 * len(ys)
        self.counts = [[0] * size, [0] * size]
        self.a = [0] * size
        self.b = [0] * size
        self.both = [0] * size

    def update(self, node, lo, hi, low_y, high_y, group, delta):
        if low_y <= lo and hi <= high_y:
            self.counts[group][node] += delta
        else:
            middle = (lo + hi) // 2
            if low_y < middle:
                self.update(2 * node, lo, middle, low_y, high_y, group, delta)
            if high_y > middle:
                self.update(2 * node + 1, middle, hi, low_y, high_y, group, delta)
        width = self.ys[hi] - self.ys[lo]
        leaf = hi - lo == 1
        for counts, lengths in zip(self.counts, (self.a, self.b)):
            if counts[node]:
                lengths[node] = width
            else:
                lengths[node] = 0 if leaf else lengths[2 * node] + lengths[2 * node + 1]
        if self.counts[0][node]:
            self.both[node] = self.b[node]
        elif self.counts[1][node]:
            self.both[node] = self.a[node]
        else:
            self.both[node] = 0 if leaf else self.both[2 * node] + self.both[2 * node + 1]

    def first_outside_segment(self):
        """Find a positive-length segment of A outside B, retaining ancestral A cover."""
        node, lo, hi = 1, 0, len(self.ys) - 1
        covered = False
        while hi - lo > 1:
            covered = covered or self.counts[0][node] > 0
            middle = (lo + hi) // 2
            left = node * 2
            available = (self.ys[middle] - self.ys[lo] - self.b[left] if covered
                         else self.a[left] - self.both[left])
            if available > 0:
                node, hi = left, middle
            else:
                node, lo = left + 1, middle
        return self.ys[lo], self.ys[hi]


def _sweep(a, b, *, difference=False, witness=False):
    """Measure A intersect B or A minus B without enumerating elementary rectangles."""
    if not a or (not difference and not b):
        return 0, None
    events, endpoints = [], set()
    for group, rectangles in enumerate((a, b)):
        for x0, y0, x1, y1 in rectangles:
            events.append((x0, group, y0, y1, 1))
            events.append((x1, group, y0, y1, -1))
            endpoints.update((y0, y1))
    ys = sorted(endpoints)
    indices = {y: i for i, y in enumerate(ys)}
    coverage = _Coverage(ys)
    area = 0
    box = previous = None
    for x, batch in groupby(sorted(events), key=lambda event: event[0]):
        length = coverage.a[1] - coverage.both[1] if difference else coverage.both[1]
        if previous is not None and length:
            area += (x - previous) * length
            if witness and box is None:
                y0, y1 = coverage.first_outside_segment()
                box = (previous, y0, x, y1)
        for _, group, y0, y1, delta in batch:
            coverage.update(1, 0, len(ys) - 1, indices[y0], indices[y1], group, delta)
        previous = x
    return area, box


def compare_cell_footprints(tree_a, walk_a, pose_a, tree_b, walk_b, pose_b, *, axis="z"):
    """Bound area and inclusion of A's footprint in B's on one world coordinate plane.

    With I ⊆ S ⊆ O, I_a minus O_b proves protrusion and O_a minus I_b
    bounds all possible protrusion. Finite unions of closed positive-area
    cell rectangles include coincident edges, so zero upper area proves inclusion.
    """
    if axis not in ("x", "y", "z"):
        raise WorldError("footprint comparison requires a world x/y/z projection axis")
    uv = [i for i, name in enumerate("xyz") if name != axis]
    frames = [projection_frame(tree, pose, uv) for tree, pose in ((tree_a, pose_a), (tree_b, pose_b))]
    # Fractions originate exclusively from binary input coordinates. A shared
    # integer scale therefore represents both independent lattices exactly.
    scale = max(value.denominator for _, origins, pitch in frames for value in (*origins, pitch))
    inner_a, outer_a = project_material_rectangles(tree_a, walk_a, frames[0], scale)
    inner_b, outer_b = project_material_rectangles(tree_b, walk_b, frames[1], scale)
    inside_lo, _ = _sweep(inner_a, inner_b)
    inside_hi, _ = _sweep(outer_a, outer_b)
    outside_lo, outside_box = _sweep(inner_a, outer_b, difference=True, witness=True)
    outside_hi, _ = _sweep(outer_a, inner_b, difference=True)

    def area_interval(lower, upper):
        return [_outward(Fraction(lower, scale * scale), -math.inf),
                _outward(Fraction(upper, scale * scale), math.inf)]

    exact_point = point = None
    if outside_box is not None:
        x0, y0, x1, y1 = outside_box
        mid = [Fraction(x0 + x1, 2 * scale), Fraction(y0 + y1, 2 * scale)]
        exact_point = list(map(str, mid))
        rounded = list(map(float, mid))
        if all(lo < Fraction(value) * scale < hi for lo, value, hi
               in zip((x0, y0), rounded, (x1, y1))):
            point = rounded
    return {
        "status": "outside" if outside_lo else "unresolved" if outside_hi else "contained",
        "axis": axis, "uv_axes": ["xyz"[i] for i in uv], "coordinate_space": "world",
        "intersection_area_interval_m2": area_interval(inside_lo, inside_hi),
        "outside_area_interval_m2": area_interval(outside_lo, outside_hi),
        "outside_witness_uv_m": point, "outside_witness_uv_exact_m": exact_point,
        "projected_rectangle_counts": {"subject_inner": len(inner_a), "subject_outer": len(outer_a),
                                       "container_inner": len(inner_b), "container_outer": len(outer_b)},
    }
