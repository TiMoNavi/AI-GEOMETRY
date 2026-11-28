"""Continuous straight-line interference of two placed, selected voxel materials."""

from fractions import Fraction
from itertools import combinations
import math
from typing import NamedTuple

from ...core.errors import WorldError
from ...core.validation import finite_number
from ..assets.voxel_assets import _decode_morton
from ..spatial.cell_cover import CellCover
from ..spatial.primitives import _along, _cross, _dot, _subtract
from ..spatial.triangle_contact import _clip


class _Band(NamedTuple):
    lo: Fraction
    hi: Fraction
    include_lo: bool
    include_hi: bool

    def contains(self, value):
        return ((self.lo < value or self.include_lo and self.lo == value)
                and (value < self.hi or self.include_hi and self.hi == value))

    def record(self):
        return {"range_t": [float(self.lo), float(self.hi)], "exact_range_t": [str(self.lo), str(self.hi)],
                "lower_inclusive": self.include_lo, "upper_inclusive": self.include_hi}


_FULL = _Band(Fraction(0), Fraction(1), True, True)


def _union(bands):
    merged = []
    for band in sorted(bands, key=lambda b: (b.lo, not b.include_lo, b.hi)):
        if not merged or (merged[-1].hi < band.lo or
                          (merged[-1].hi == band.lo and not (merged[-1].include_hi or band.include_lo))):
            merged.append(band)
            continue
        prev = merged[-1]
        if band.hi > prev.hi or band.hi == prev.hi and band.include_hi:
            merged[-1] = _Band(prev.lo, band.hi, prev.include_lo, band.include_hi)
    return merged


def _axes(edges_a, edges_b):
    """Exact SAT normals for two parallelepipeds from their six edge directions."""
    result = set()
    for first, second in combinations((*edges_a, *edges_b), 2):
        vector = _cross(first, second)
        first_nonzero = next((v for v in vector if v), None)
        if first_nonzero is not None:
            result.add(tuple(q / first_nonzero for q in vector))
    return sorted(result)


class _Projection:
    def __init__(self, cover, edges, axes):
        self.cover = cover
        self.cache = {}
        self.projections = []
        origin = cover.frame.point(cover.origin)
        for axis in axes:
            directions = tuple(_dot(axis, edge) for edge in edges)
            self.projections.append((_dot(axis, origin), directions,
                                     sum(min(0, q) for q in directions), sum(max(0, q) for q in directions)))

    def for_node(self, node):
        if node not in self.cache:
            index = _decode_morton(node.morton, node.depth)
            width = self.cover.width / (1 << node.depth)
            intervals = []
            for origin, direction, lo, hi in self.projections:
                start = origin + width * _dot(index, direction)
                intervals.append((start + width * lo, start + width * hi))
            self.cache[node] = intervals
        return self.cache[node]


def _crossing(a, b, speeds):
    """Closed material intersection and strict interior intersection in [0,1]."""
    lo, hi, include_lo, include_hi = _FULL
    grazing = False
    for (low_a, high_a), (low_b, high_b), speed in zip(a, b, speeds):
        if not speed:
            if high_a < low_b or high_b < low_a:
                return None, None
            grazing |= high_a == low_b or high_b == low_a
            continue
        entry, exit_time = (low_b - high_a) / speed, (high_b - low_a) / speed
        if speed < 0:
            entry, exit_time = exit_time, entry
        if entry >= lo:
            lo, include_lo = entry, False
        if exit_time <= hi:
            hi, include_hi = exit_time, False
        if lo > hi:
            return None, None
    contact = _Band(lo, hi, True, True)
    overlap = None if grazing or lo == hi else _Band(lo, hi, include_lo, include_hi)
    return contact, overlap


def _witness(a, b, t):
    return {"moving": {"depth": a.depth, "morton": a.morton},
            "fixed": {"depth": b.depth, "morton": b.morton}, "t": float(t), "t_exact": str(t)}


def _end_face(first, second, a, b, delta):
    if not first.frame.aligned or not second.frame.aligned:
        return _oriented_end_face(first, second, a, b, delta)
    a_min, a_max = first.geometry(a)
    b_min, b_max = second.geometry(b)
    low = [max(x + d, y) for x, d, y in zip(a_min, delta, b_min)]
    high = [min(x + d, y) for x, d, y in zip(a_max, delta, b_max)]
    flat = [i for i in range(3) if low[i] == high[i]]
    if len(flat) != 1:
        return None
    normal_axis, = flat
    normal = [0, 0, 0]
    normal[normal_axis] = 1 if low[normal_axis] == b_max[normal_axis] else -1
    u, v = (i for i in range(3) if i != normal_axis)
    area = (high[u] - low[u]) * (high[v] - low[v])
    return {**_witness(a, b, 1), "bounds_world_m": [list(map(float, low)), list(map(float, high))],
            "fixed_to_moving_normal": normal, "area_m2": float(area), "area_exact_m2": str(area)}


def _oriented_end_face(first, second, a, b, delta):
    """Clip a coplanar moving face to a fixed voxel face in its local frame."""
    # Populate the oriented solid leaf before requesting its world-space box.
    first.geometry(a)
    moving = first.oriented_box(a)
    world_corner = _along(moving.origin, delta, 1)
    corner = second.frame.local_point(world_corner)
    edges = [_subtract(second.frame.local_point(_along(world_corner, edge, 1)), corner) for edge in moving.edges]
    width = second.width / (1 << b.depth)
    low = [o + width * i for o, i in zip(second.origin, _decode_morton(b.morton, b.depth))]
    for axis in range(3):
        crossing = [edge for edge in edges if edge[axis]]
        if len(crossing) != 1:
            continue
        normal_edge, = crossing
        other = _along(corner, normal_edge, 1)
        lo, hi = sorted((corner, other), key=lambda p: p[axis])
        if lo[axis] == low[axis] + width:
            face, sign = lo, 1
        elif hi[axis] == low[axis]:
            face, sign = hi, -1
        else:
            continue
        side_a, side_b = (edge for edge in edges if not edge[axis])
        polygon = [face, _along(face, side_a, 1), _along(_along(face, side_a, 1), side_b, 1), _along(face, side_b, 1)]
        for i in ((axis + 1) % 3, (axis + 2) % 3):
            polygon = _clip(polygon, [p[i] - low[i] for p in polygon])
            polygon = _clip(polygon, [low[i] + width - p[i] for p in polygon])
        if len(polygon) < 3:
            continue
        points = [second.frame.point(p) for p in polygon]
        # The vector area of an ordered convex polygon is half its edge cross-sum.
        triangles = [_cross(_subtract(p, points[0]), _subtract(q, points[0])) for p, q in zip(points[1:], points[2:])]
        area_vector = [sum(component) / 2 for component in zip(*triangles)]
        area_sq = _dot(area_vector, area_vector)
        if not area_sq:
            continue
        area = math.sqrt(float(area_sq))
        fixed_norm = second.frame.cube(low, width).normals[axis]
        scaled = [v / max(map(abs, fixed_norm)) for v in fixed_norm]
        length = math.hypot(*scaled)
        normal = [sign * float(v) / length for v in scaled]
        bounds = [list(map(float, map(fn, zip(*points)))) for fn in (min, max)]
        return {**_witness(a, b, 1), "bounds_world_m": bounds, "polygon_world_m": [list(map(float, p)) for p in points],
                "fixed_to_moving_normal": normal, "area_m2": area, "area_squared_exact_m4": str(area_sq)}
    return None


def check_cell_translation(tree_a, walk_a, pose_a, tree_b, walk_b, pose_b, *, delta_m, max_pairs=4096,
                           separation_proof=None):
    """Test one linear translation at fixed orientation against a stationary selection.

    Closed contact includes penetration. The status classifies positive-volume
    interference only. Untested pairs inherit their last certified time window.
    All calculations use the exact stored pose coefficients and cell addresses.
    """
    if (not isinstance(delta_m, (list, tuple)) or len(delta_m) != 3
            or not all(map(finite_number, delta_m))):
        raise WorldError("delta_m requires three finite world coordinates in metres")
    if type(max_pairs) is not int or not 1 <= max_pairs <= 65536:
        raise WorldError("max_pairs must be an integer from 1 through 65536")
    first, second = CellCover(tree_a, walk_a, pose_a), CellCover(tree_b, walk_b, pose_b)
    delta = tuple(map(Fraction, delta_m))
    edges_a, edges_b = (cover.frame.cube((0, 0, 0), 1).edges for cover in (first, second))
    axes = _axes(edges_a, edges_b)
    proj_a, proj_b = _Projection(first, edges_a, axes), _Projection(second, edges_b, axes)
    speeds = [_dot(axis, delta) for axis in axes]
    pending = []
    if separation_proof is None and first.root is not None and second.root is not None:
        pending.append((first.root, second.root, _FULL, _FULL))
    known_contact, known_overlap, possible_contact, possible_overlap = [], [], [], []
    visited = excluded = 0
    overlap_witness = contact_witness = end_face_witness = None
    while pending and visited < max_pairs:
        a, b, _, _ = pending.pop()
        visited += 1
        contact, overlap = _crossing(proj_a.for_node(a), proj_b.for_node(b), speeds)
        if contact is None:
            excluded += 1
            continue
        if a.children or b.children:
            if not b.children or a.children and first.width / (1 << a.depth) >= second.width / (1 << b.depth):
                pending.extend((child, b, contact, overlap) for child in reversed(a.children))
            else:
                pending.extend((a, child, contact, overlap) for child in reversed(b.children))
            continue
        possible_contact.append(contact)
        if overlap is not None:
            possible_overlap.append(overlap)
        if a.solid is not a or b.solid is not b:
            continue
        known_contact.append(contact)
        if contact_witness is None:
            contact_witness = _witness(a, b, contact.lo)
        if overlap is not None:
            known_overlap.append(overlap)
            if overlap_witness is None:
                overlap_witness = _witness(a, b, (overlap.lo + overlap.hi) / 2)
        if end_face_witness is None and contact.hi == 1 and (overlap is None or not overlap.contains(1)):
            end_face_witness = _end_face(first, second, a, b, delta)

    for _, _, contact, overlap in pending:
        possible_contact.append(contact)
        if overlap is not None:
            possible_overlap.append(overlap)
    known_contact, known_overlap = _union(known_contact), _union(known_overlap)
    possible_contact, possible_overlap = _union(possible_contact), _union(possible_overlap)
    empty = first.root is None or second.root is None
    if separation_proof is not None:
        stop = "disjoint_swept_occupied_envelopes"
    elif empty:
        stop = "empty_material_cover"
    elif pending:
        stop = "pair_budget_reached"
    elif known_contact == possible_contact and known_overlap == possible_overlap:
        stop = "bounds_met"
    elif walk_a["frontier"] or walk_b["frontier"]:
        stop = "selection_budget_reached"
    else:
        stop = "occupancy_resolution_limit"
    end_known = any(band.contains(1) for band in known_overlap)
    end_possible = any(band.contains(1) for band in possible_overlap)
    return {"status": "blocked" if known_overlap else "unresolved" if possible_overlap else "clear",
            "coordinate_space": "world", "delta_m": list(delta_m), "parameter_interval": [0, 1],
            "predicate": "positive_volume_interference", "stop_reason": stop,
            **({"separation_proof": separation_proof} if separation_proof is not None else {}),
            "pair_tests": visited, "pruned_pairs": excluded, "remaining_pairs": len(pending),
            "definite_overlap_intervals": [b.record() for b in known_overlap],
            "possible_overlap_intervals": [b.record() for b in possible_overlap],
            "definite_contact_intervals": [b.record() for b in known_contact],
            "possible_contact_intervals": [b.record() for b in possible_contact],
            "end_status": "blocked" if end_known else "unresolved" if end_possible else "clear",
            "contact_witness": contact_witness, "overlap_witness": overlap_witness,
            "end_face_contact_witness": end_face_witness}
