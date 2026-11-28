"""Least-squares registration of two unordered planar landmark sets in metres."""

from itertools import islice, permutations
import math

from ...core.errors import WorldError
from ...core.validation import finite_number


MAX_MATCHES = 64


def _center(points):
    anchor = points[0]
    offsets = [p - anchor for p in points]
    mean = complex(math.fsum(p.real for p in offsets) / len(points),
                   math.fsum(p.imag for p in offsets) / len(points))
    return anchor + mean, [p - mean for p in offsets]


def _scale_for_covariance(points):
    # Positive powers of two preserve the fitted angle while keeping products
    # of very large or small metre coordinates in floating-point range.
    _, exponent = math.frexp(max(abs(p) for p in points))
    return [complex(math.ldexp(p.real, -exponent), math.ldexp(p.imag, -exponent)) for p in points]


def _points(values):
    if not isinstance(values, (list, tuple)) or not 2 <= len(values) <= 8:
        raise WorldError("each set must contain 2 to 8 planar landmarks")
    points = []
    for point in values:
        if (not isinstance(point, (list, tuple)) or len(point) != 2
                or not all(finite_number(x) for x in point)):
            raise WorldError("each planar landmark must contain two finite coordinates in metres")
        points.append(complex(*point))
    if len(set(points)) != len(points):
        raise WorldError("landmarks within a set must be distinct")
    return points


def match_planar_landmarks(source_xy_m, target_xy_m, rms_tolerance_m, permutation_budget=720,
                           *, evaluate_candidate=None):
    """For each tested bijection, minimize RMS over rotation and translation only.

    Target indices follow source order. A reported rotation is about the source
    centroid, followed by its displacement. A budget-limited search cannot
    establish uniqueness. The first 64 accepted bijections are returned in
    lexicographic index order and all accepted bijections are counted.
    """
    source, target = _points(source_xy_m), _points(target_xy_m)
    if len(source) != len(target):
        raise WorldError("landmark sets must have equal lengths")
    if not finite_number(rms_tolerance_m) or rms_tolerance_m < 0:
        raise WorldError("rms_tolerance_m must be finite and non-negative")
    if type(permutation_budget) is not int or not 1 <= permutation_budget <= 40320:
        raise WorldError("permutation_budget must be an integer between 1 and 40320")
    try:
        pivot, source = _center(source)
        target_pivot, target = _center(target)
        delta = target_pivot - pivot
        if not all(math.isfinite(abs(z)) for z in (pivot, target_pivot, delta)):
            raise ValueError
        source_directions = _scale_for_covariance(source)
        target_directions = _scale_for_covariance(target)
        matches = []
        accepted = tested = 0
        total = math.factorial(len(source))
        for order in islice(permutations(range(len(target))), permutation_budget):
            tested += 1
            paired = [target[i] for i in order]
            products = [s.conjugate() * target_directions[i] for s, i in zip(source_directions, order)]
            covariance = complex(math.fsum(z.real for z in products), math.fsum(z.imag for z in products))
            if not math.isfinite(abs(covariance)):
                raise ValueError
            rotation = covariance / abs(covariance) if covariance else 1 + 0j
            residuals = [abs(rotation * s - t) for s, t in zip(source, paired)]
            rms = math.hypot(*residuals) / math.sqrt(len(source))
            if not math.isfinite(rms):
                raise ValueError
            if rms <= rms_tolerance_m:
                candidate = {
                    "target_indices": list(order),
                    "rotation_deg": math.degrees(math.atan2(rotation.imag, rotation.real)),
                    "rotation_determined": bool(covariance),
                    "pivot_xy_m": [pivot.real, pivot.imag],
                    "pivot_delta_xy_m": [delta.real, delta.imag],
                    "rms_m": rms, "max_residual_m": max(residuals),
                }
                if evaluate_candidate is not None:
                    candidate = evaluate_candidate(candidate)
                    if candidate is None:
                        continue
                accepted += 1
                if len(matches) < MAX_MATCHES:
                    matches.append(candidate)
    except (OverflowError, ValueError) as exc:
        raise WorldError("landmark coordinates exceed the numeric range for registration") from exc
    return {"rms_tolerance_m": rms_tolerance_m, "permutations_tested": tested, "permutations_total": total,
            "search_complete": tested == total, "accepted_count": accepted,
            "candidates_complete": tested == total and accepted == len(matches), "candidates": matches}
