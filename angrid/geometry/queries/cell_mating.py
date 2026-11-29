"""Propose a common planar rigid pose for material and void features in voxel selections."""

from fractions import Fraction
from itertools import combinations, permutations
import math
import sys

from ...core.errors import WorldError
from ...core.rotation import axis_angle_rotation, rotate_bounds, rotation_matrix, valid_axes
from ...core.validation import finite_number
from ..editing.planar_registration import MAX_MATCHES, match_planar_landmarks
from .cell_measurements import measure_selection
from .queries import _float_enclosure, distance_interval


def _feature_center(feature, uv):
    tree, walk, (orientation, translation), occupancy = feature
    if occupancy not in ("solid", "empty") or not valid_axes(orientation):
        raise WorldError("a feature requires solid or empty occupancy and a rigid instance pose")
    if occupancy == "empty":
        if not walk.get("regions") or any(r["depth"] == 0 for r in walk["regions"]):
            raise WorldError("an empty feature requires a bounded local selection inside the part root")
        # Known void becomes the inner cover. Boundary, unknown and frontier
        # remain possible void, exactly as they remain possible material.
        swap = {"solid": "empty", "empty": "solid"}
        walk = {**walk, "cells": [{**c, "state": swap.get(c["state"], c["state"])} for c in walk["cells"]]}
    supports = measure_selection(tree, walk)["support_intervals_m"]
    if supports is None:
        return None
    # The local AABB midpoint defines a datum fixed to the feature. Recomputing
    # a world AABB midpoint after rotation can move the datum on asymmetric parts.
    centers = [[(Fraction(supports[a]["min"][i]) + Fraction(supports[a]["max"][i])) / 2
                for i in (0, 1)] for a in "xyz"]
    lo, hi = rotate_bounds(orientation, *(tuple(column) for column in zip(*centers)))
    return tuple((lo[i] + Fraction(translation[i]), hi[i] + Fraction(translation[i])) for i in uv)


def _distance(a, b):
    """Conservative Euclidean separation interval for two possible center boxes."""
    gaps = [max(0, bl - ah, al - bh) for (al, ah), (bl, bh) in zip(a, b)]
    far = [max(abs(al - bh), abs(ah - bl)) for (al, ah), (bl, bh) in zip(a, b)]
    return [distance_interval(sum(x*x for x in gaps))[0], distance_interval(sum(x*x for x in far))[1]]


def _winding(a, b, c):
    """Certify the handedness of a triangle for every allowed choice of its three centers."""
    def edge(p, q):
        return [(ql - ph, qh - pl) for (pl, ph), (ql, qh) in zip(p, q)]

    (bx, by), (cx, cy) = edge(a, b), edge(a, c)
    positive = [x * y for x in bx for y in cy]
    negative = [x * y for x in by for y in cx]
    return 1 if min(positive) > max(negative) else -1 if max(positive) < min(negative) else 0


def _midpoints(boxes):
    return [tuple((lo + hi) / 2 for lo, hi in box) for box in boxes]


def _candidate(source, target, order, angle, axis, uv, tolerance):
    rotation = rotation_matrix(axis_angle_rotation(axis, angle))
    rows = [[Fraction(rotation[i][j]) for j in uv] for i in uv]
    transformed = []
    for box in source:
        limits = []
        for row in rows:
            terms = [(q * lo, q * hi) for q, (lo, hi) in zip(row, box)]
            limits.append((sum(min(pair) for pair in terms), sum(max(pair) for pair in terms)))
        transformed.append(limits)
    paired = [target[i] for i in order]
    # Average midpoint displacement with exact matrix coefficients, then check
    # the rounded translation actually returned for the two world edit tools.
    delta = []
    for j in (0, 1):
        displacement = sum(sum(b[j]) - sum(a[j]) for a, b in zip(transformed, paired)) / (2 * len(order))
        delta.append(float(displacement))
    residuals = []
    for box, fixed in zip(transformed, paired):
        placed = [(lo + Fraction(d), hi + Fraction(d)) for (lo, hi), d in zip(box, delta)]
        residuals.append(_distance(placed, fixed))
    world_delta = [0., 0., 0.]
    for i, d in zip(uv, delta):
        world_delta[i] = d
    upper = max(interval[1] for interval in residuals)
    return {"target_indices": list(order), "axis": axis, "pivot_m": [0., 0., 0.],
            "rotation_deg": angle, "translation_m": world_delta, "residual_intervals_m": residuals,
            "max_residual_upper_m": upper, "status": "within_tolerance" if upper <= tolerance else "unresolved"}


def match_cell_features(moving, fixed, *, axis="z", tolerance_m=.001):
    """Match 2–6 unordered feature centers with a rotation about one axis and a planar translation.

    The locked axial displacement is zero. Each candidate bounds every center
    residual independently. Socket walls, shape containment, seating and travel
    are separate geometric predicates.
    """
    if axis not in ("x", "y", "z") or not finite_number(tolerance_m) or tolerance_m < 0:
        raise WorldError("feature registration requires a world x/y/z axis and a nonnegative finite tolerance")
    if not (isinstance(moving, (tuple, list)) and isinstance(fixed, (tuple, list))
            and 2 <= len(moving) == len(fixed) <= 6):
        raise WorldError("feature registration requires equally sized groups of 2 to 6 features")
    normal = "xyz".index(axis)
    uv = ((normal + 1) % 3, (normal + 2) % 3)  # Right handed for all three axes.
    source = [_feature_center(item, uv) for item in moving]
    target = [_feature_center(item, uv) for item in fixed]

    def intervals(boxes):
        return [None if box is None else [[_float_enclosure(lo)[0], _float_enclosure(hi)[1]]
                                          for lo, hi in box] for box in boxes]

    result = {"alignment_target": "projected_feature_centers", "feature_datum": "asset_local_bounds_center",
              "candidate_scope": "one_midpoint_fit_per_surviving_correspondence",
              "axis": axis, "uv_axes": ["xyz"[i] for i in uv], "tolerance_m": tolerance_m,
              "moving_center_intervals_uv_m": intervals(source), "fixed_center_intervals_uv_m": intervals(target),
              "status": "unresolved", "candidates": [], "permutations_total": math.factorial(len(moving)),
              "permutations_tested": 0, "excluded_correspondences": 0, "within_tolerance_count": 0,
              "candidates_complete": False}
    if None in source or None in target:
        return {**result, "stop_reason": "feature_has_no_confirmed_occupancy"}
    moving_points = [tuple(map(float, p)) for p in _midpoints(source)]
    fixed_points = [tuple(map(float, p)) for p in _midpoints(target)]
    if len(set(moving_points)) < len(source) or len(set(fixed_points)) < len(target):
        return {**result, "stop_reason": "projected_feature_midpoints_indistinguishable"}

    pairs = list(combinations(range(len(source)), 2))
    source_spacing = [_distance(source[i], source[j]) for i, j in pairs]
    target_spacing = {(i, j): _distance(target[i], target[j]) for i, j in pairs}
    twice_tolerance = 2 * Fraction(tolerance_m)
    triples = list(combinations(range(len(source)), 3))
    source_winding = {ids: _winding(*(source[i] for i in ids)) for ids in triples}
    # A successful transformed point must lie in its target box expanded by t.
    # Opposite certified winding there rules out even a perfectly congruent mirror image.
    tolerance = Fraction(tolerance_m)
    expanded = [[(lo - tolerance, hi + tolerance) for lo, hi in box] for box in target]
    target_winding = {ids: _winding(*(expanded[i] for i in ids)) for ids in permutations(range(len(target)), 3)}
    candidates = []
    for order in permutations(range(len(source))):
        result["permutations_tested"] += 1
        # A rigid pose preserves pair spacing. If each landmark may miss by t,
        # the two spacings may differ by at most 2t, regardless of the pose.
        for (i, j), (sl, sh) in zip(pairs, source_spacing):
            tl, th = target_spacing[tuple(sorted((order[i], order[j])))]
            if Fraction(sl) - Fraction(th) > twice_tolerance or Fraction(tl) - Fraction(sh) > twice_tolerance:
                result["excluded_correspondences"] += 1
                break
        else:
            if any(source_winding[ids] * target_winding[tuple(order[i] for i in ids)] < 0 for ids in triples):
                result["excluded_correspondences"] += 1
                continue
            fit = match_planar_landmarks(moving_points, [fixed_points[i] for i in order],
                                         sys.float_info.max, permutation_budget=1)["candidates"][0]
            candidate = _candidate(source, target, order, fit["rotation_deg"], axis, uv, tolerance_m)
            candidates.append(candidate)
    candidates.sort(key=lambda c: (c["max_residual_upper_m"], c["target_indices"]))
    matched = sum(c["status"] == "within_tolerance" for c in candidates)
    return {**result, "status": "matched" if matched else "unresolved" if candidates else "excluded",
            "stop_reason": "all_correspondences_evaluated", "within_tolerance_count": matched,
            "candidates": candidates[:MAX_MATCHES], "candidates_complete": len(candidates) <= MAX_MATCHES}
