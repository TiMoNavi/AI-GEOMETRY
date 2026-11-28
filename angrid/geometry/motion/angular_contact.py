"""Continuous separating-axis predicates for a rotating and a fixed convex polygon."""

from collections import defaultdict
from fractions import Fraction
from math import atan, degrees, floor, isqrt


class UnresolvedRotation(Exception):
    """A requested geometry or event ordering lacks a certificate."""


def merge_intervals(intervals):
    """Union of intervals (low, high, include_low, include_high), including points."""
    merged = []
    for lo, hi, left, right in sorted(intervals, key=lambda s: (s[0], not s[2], s[1])):
        if lo > hi or (lo == hi and not (left and right)):
            continue
        if not merged or lo > merged[-1][1] or (lo == merged[-1][1] and not (left or merged[-1][3])):
            merged.append([lo, hi, left, right])
            continue
        last = merged[-1]
        if hi > last[1]:
            last[1], last[3] = hi, right
        elif hi == last[1]:
            last[3] |= right
    return merged


def _half_planes(first, second, direction):
    # For each inward half-plane, some vertex of the other polygon must
    # be inside. Strict inequalities test positive-area intersection.
    from shapely.geometry.polygon import orient

    outer, inner = ([(Fraction(x), Fraction(y)) for x, y in orient(p).exterior.coords[:-1]]
                    for p in (first, second))
    groups = []
    for (x, y), (u, v) in zip(outer, outer[1:] + outer[:1]):
        dx, dy = u - x, v - y
        groups.append([(dx * q - dy * p, direction * (dx * p + dy * q), dy * x - dx * y)
                       for p, q in inner])
    return groups


def _roots(a, b, c):
    """Canonical roots as rational centres plus/minus a square root."""
    if not a:
        return [(-c / b, 0, 0)] if b else []
    center = -b / (2 * a)
    radicand = center**2 - c / a
    if radicand < 0:
        return []
    p, q = isqrt(radicand.numerator), isqrt(radicand.denominator)
    if p * p == radicand.numerator and q * q == radicand.denominator:
        offset = Fraction(p, q)
        return [(center + sign * offset, 0, 0) for sign in (-1, 1)]
    # Two rational quadratics sharing an irrational root have the same
    # monic quadratic. This key groups simultaneous events exactly.
    return [(center, sign, radicand) for sign in (-1, 1)]


def _root_bounds(root):
    center, sign, radicand = root
    if not sign:
        return center, center
    scale = 1 << 144
    lower = isqrt((radicand.numerator * scale**2) // radicand.denominator)
    ends = [center + Fraction(sign * n, scale) for n in (lower, lower + 1)]
    return min(ends), max(ends)


def _quadrant(groups, quadrant, reference):
    # In each 90 degree chart, t = tan(phi/2) ranges from 0 to 1.
    # cos(phi)=(1-t²)/(1+t²), sin(phi)=2t/(1+t²).
    flat = []
    owners = defaultdict(set)
    group_ranges = []
    for group in groups:
        begin = len(flat)
        for a, b, c in group:
            a, b = ((a, b), (b, -a), (-a, -b), (-b, a))[quadrant % 4]
            poly = (c - a, 2 * b, c + a)
            for root in _roots(*poly):
                owners[root].add(len(flat))
            flat.append(poly)
        group_ranges.append((begin, len(flat)))

    for endpoint in (Fraction(0), Fraction(1)):
        owners[(endpoint, 0, 0)]  # keep both chart boundaries
    ordered = []
    for root, indices in owners.items():
        lo, hi = _root_bounds(root)
        if hi >= 0 and lo <= 1:
            ordered.append((lo, hi, indices))
    ordered.sort(key=lambda item: item[0])
    if any(left[1] >= right[0] for left, right in zip(ordered, ordered[1:])):
        raise UnresolvedRotation("angular_roots_too_close_to_order")

    def relation(signs):
        return min(max(signs[i:j]) for i, j in group_ranges)

    def sign(value):
        return (value > 0) - (value < 0)

    signs = [sign(c) for _, _, c in flat]
    contact, overlap = [], []

    def record(state, interval):
        if state >= 0:
            contact.append(interval)
        if state > 0:
            overlap.append(interval)

    # Keep the order of feature events even when their displayed angles would
    # coincide. Only boundaries of the final contact/overlap sets need distinct
    # floating-point angles; many feature events do not change either relation.
    for i, (_, hi, indices) in enumerate(ordered):
        for index in indices:
            signs[index] = 0
        record(relation(signs), (i, i, True, True))
        if i + 1 == len(ordered):
            break
        inside = (hi + ordered[i + 1][0]) / 2
        for index in indices:
            a, b, c = flat[index]
            signs[index] = sign((a * inside + b) * inside + c)
        record(relation(signs), (i, i + 1, False, False))
    contact, overlap = merge_intervals(contact), merge_intervals(overlap)
    boundaries = {0, len(ordered) - 1}
    for intervals in (contact, overlap):
        for lo, hi, _, _ in intervals:
            boundaries.update((lo, hi))
    start_angle = reference + 90.0 * quadrant
    angles = {}
    previous = None
    for i in sorted(boundaries):
        lo, hi, _ = ordered[i]
        angle = start_angle + degrees(2 * atan(float((lo + hi) / 2)))
        if previous is not None and angle <= previous:
            raise UnresolvedRotation("angular_roots_below_output_precision")
        angles[i] = angle
        previous = angle

    def mapped(intervals):
        return [(angles[a], angles[b], left, right) for a, b, left, right in intervals]

    return mapped(contact), mapped(overlap), len(ordered)


def convex_rotation_intervals(moving, fixed, angle_range, reference, feature_budget):
    size = 2 * (len(moving.exterior.coords) - 1) * (len(fixed.exterior.coords) - 1)
    if size > feature_budget:
        raise UnresolvedRotation("feature_budget_exhausted")
    groups = _half_planes(fixed, moving, 1) + _half_planes(moving, fixed, -1)
    low, high = angle_range
    contacts, overlaps, event_count = [], [], 0
    first_chart = floor((low - reference) / 90)
    last_chart = floor((high - reference) / 90)
    for quadrant in range(first_chart, last_chart + 1):
        contact, overlap, count = _quadrant(groups, quadrant, reference)
        event_count += count
        for target, intervals in ((contacts, contact), (overlaps, overlap)):
            for a, b, left, right in intervals:
                target.append((max(a, low), min(b, high), a < low or left, b > high or right))
    return merge_intervals(contacts), merge_intervals(overlaps), event_count
