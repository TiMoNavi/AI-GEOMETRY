"""Fit part-local geometric datums to the bounded support of boundary candidates."""

from fractions import Fraction
from math import lcm

import numpy as np

from ...core.errors import WorldError
from ..assets.voxel_assets import _decode_morton
from ..spatial.primitives import _cross, _dot, _subtract
from .queries import _float_enclosure, distance_interval


def _address(cell):
    return {"depth": cell["depth"], "morton": cell["morton"]}


def _norm_upper(vector):
    return Fraction(distance_interval(_dot(vector, vector))[1])


def _orientation(centers, halves, kind):
    """PCA proposes an orientation. Separated witness boxes bound its ambiguity."""
    count = len(centers)
    if count < (2 if kind == "axis" else 3):
        return None, None, []
    points = np.asarray(centers, dtype=float)
    centered = points - points.mean(axis=0)
    values, vectors = np.linalg.eigh(centered.T @ centered)
    gap = values[2] - values[1] if kind == "axis" else values[1] - values[0]
    if gap <= values[2] * 1e-12:
        return None, None, []
    direction = vectors[:, 2 if kind == "axis" else 0]
    if direction[np.argmax(np.abs(direction))] < 0:
        direction = -direction
    # Exact dyadic coefficients also describe the orientation returned as JSON.
    coef = tuple(int(round(x * 2**30)) for x in direction)
    scores = centered @ vectors[:, 2]
    a, b = int(np.argmin(scores)), int(np.argmax(scores))
    baseline = _subtract(centers[b], centers[a])
    indices = [a, b]
    radius_factor = Fraction(distance_interval(Fraction(3))[1])
    dv = (halves[a] + halves[b]) * radius_factor
    normal, perturbation = baseline, dv
    if kind == "plane":
        # Pick a third cell with the largest altitude above the baseline.
        cross = np.cross(points - points[a], baseline)
        c = int(np.argmax(np.einsum("ij,ij->i", cross, cross)))
        indices.append(c)
        edge = _subtract(centers[c], centers[a])
        normal = _cross(baseline, edge)
        dw = (halves[a] + halves[c]) * radius_factor
        perturbation = _norm_upper(baseline)*dw + _norm_upper(edge)*dv + dv*dw
    magnitude = Fraction(distance_interval(Fraction(_dot(normal, normal)))[0])
    if magnitude <= perturbation:
        return coef, 90., indices
    # A vector displaced by <r changes direction by at most asin(r/length).
    # For unsigned angles, asin(x) in degrees <= 90*x. This avoids introducing
    # a platform-dependent inverse-trigonometric rounding error in the bound.
    mismatch = _cross(normal, coef)
    mismatch_sq = Fraction(_dot(mismatch, mismatch), _dot(normal, normal) * _dot(coef, coef))
    sine = Fraction(distance_interval(mismatch_sq)[1])
    bound = min(Fraction(90), 90 * (perturbation / magnitude + sine))
    return coef, _float_enclosure(bound)[1], indices


def _residual(centers, halves, factor, origin, anchor, coef, kind):
    """Enclose the maximum witness distance to the emitted, rounded datum."""
    p = [(Fraction(x) - o) / factor for x, o in zip(anchor, origin)]
    den = lcm(*(v.denominator for v in p))
    base = tuple(int(v * den) for v in p)
    # Cells at one depth have the same radius, so only their maximum center
    # distance needs a square root to bound the maximum witness distance.
    maxima = {}
    ranked = []
    norm_sq = _dot(coef, coef) if coef else 1
    for center, half in zip(centers, halves):
        v = tuple(x * den - y for x, y in zip(center, base))
        if kind == "point":
            sq = _dot(v, v)
        elif kind == "axis":
            cross = _cross(v, coef)
            sq = _dot(cross, cross)
        else:
            sq = _dot(v, coef)**2
        maxima[half] = max(maxima.get(half, 0), sq)
        ranked.append((half, sq))

    lower = upper = Fraction(0)
    # For planes the projected half-extent of the cube is exact; for lines
    # and points the circumsphere encloses every possible witness.
    rad_sq = Fraction(sum(map(abs, coef))**2, norm_sq) if kind == "plane" else Fraction(3)
    rad = Fraction(distance_interval(rad_sq)[1])
    for half, sq in maxima.items():
        d_lo, d_hi = map(Fraction, distance_interval(Fraction(sq, den*den*norm_sq)))
        lower = max(lower, d_lo - half * rad)
        upper = max(upper, d_hi + half * rad)
    return [_float_enclosure(lower * factor)[0], _float_enclosure(upper * factor)[1]], ranked


def fit_cell_datum(tree, walk, *, kind):
    """Fit a datum under the model that each boundary candidate contains a feature witness.

    For an axis/plane, angle uncertainty assumes all witnesses share that
    line/plane. The anchor represents the equal-weight mean of one point per
    candidate leaf, hence belongs to that common flat under the same model.
    """
    if kind not in ("point", "axis", "plane"):
        raise WorldError("kind must be point, axis or plane")
    boundary, pending = [], []
    for cell in walk["cells"]:
        state = cell["state"]
        if state == "boundary" and (cell.get("evidence_depth", cell["depth"]) == cell["depth"]
                                   and cell.get("evidence_morton", cell["morton"]) == cell["morton"]):
            boundary.append(cell)
        elif state in ("boundary", "unknown", "mixed"):
            pending.append((_address(cell), "uncertain_occupancy"))
        elif state not in ("solid", "empty"):
            raise WorldError(f"unsupported cell state: {state}")
    pending = [(_address(cell), "unread_frontier") for cell in walk["frontier"]] + pending
    out = {"status": "unresolved", "datum": None, "candidate_datum": None, "kind": kind,
           "coordinate_space": "asset_local", "source_geometry_certified": False,
           "model_assumption": ("each observed boundary cell contains a target feature witness"
                                + {"point": "", "axis": " and witnesses share a line",
                                   "plane": " and witnesses share a plane"}[kind]),
           "anchor_definition": "equal_weight_mean_of_one_witness_per_observed_boundary_cell",
           "bounds_scope": "observed_boundary_candidates_only",
           "orientation_sign_ambiguous": kind != "point",
           "boundary_cell_count": len(boundary), "pending_cell_count": len(pending),
           "support_bounds_m": None, "residual_interval_m": None, "position_error_upper_m": None,
           "direction_error_upper_deg": None, "direction_witness_regions": []}
    reason = "no_observed_boundary"
    if boundary:
        max_depth = tree["max_depth"]
        # Integer centers and half widths in half-finest-cell units avoid losing
        # local variations at large coordinates and work across mixed depths.
        halves = [1 << (max_depth - c["depth"]) for c in boundary]
        centers = [tuple((2*i+1)*h for i in _decode_morton(c["morton"], c["depth"]))
                   for c, h in zip(boundary, halves)]
        factor = Fraction(tree["root_size_m"]) / (2 << max_depth)
        origin = tuple(map(Fraction, tree["origin_m"]))
        count = len(centers)
        mean = [o + factor * Fraction(sum(v), count) for o, v in zip(origin, zip(*centers))]
        anchor = [float(x) for x in mean]
        spread = factor * Fraction(sum(halves), count)
        out["position_error_upper_m"] = float(_norm_upper([abs(Fraction(p) - m) + spread
                                                           for p, m in zip(anchor, mean)]))
        out["support_bounds_m"] = {
            "min": [_float_enclosure(o + factor * min(v[i]-h for v, h in zip(centers, halves)))[0]
                    for i, o in enumerate(origin)],
            "max": [_float_enclosure(o + factor * max(v[i]+h for v, h in zip(centers, halves)))[1]
                    for i, o in enumerate(origin)]}
        coef, angle, indices = (None, None, []) if kind == "point" else _orientation(centers, halves, kind)
        out["direction_witness_regions"] = [_address(boundary[i]) for i in indices]
        out["direction_error_upper_deg"] = angle
        ranks = [(h, 0) for h in halves]
        reason = "insufficient_directional_span"
        if kind == "point" or (coef is not None and angle < 90):
            candidate = {"kind": kind, "point_m": anchor}
            if coef:
                field = "normal" if kind == "plane" else "direction"
                candidate[field] = [v / 2**30 for v in coef]
            residual, ranks = _residual(centers, halves, factor, origin, anchor, coef, kind)
            out.update(candidate_datum=candidate, residual_interval_m=residual)
            if pending:
                reason = "selection_has_unresolved_regions"
            elif kind != "point" and residual[0] > 0:
                reason = "fitted_datum_misses_boundary_cells"
            else:
                out.update(status="fitted", datum=candidate)
                reason = "observed_support_fitted"
        # Revisit the cells defining the directional error before equally coarse
        # neighbours. These distant baselines can otherwise disappear in a top-k page.
        anchors = set(indices)
        pending.extend((_address(boundary[i]), "direction_error_witness") for i in dict.fromkeys(indices))
        ordered = sorted((i for i in range(count) if i not in anchors), key=lambda i: ranks[i], reverse=True)
        pending.extend((_address(boundary[i]), "inspect_boundary_candidate") for i in ordered)
    out["stop_reason"] = reason
    out["recheck_candidates"] = [{"region": addr, "reason": why} for addr, why in pending[:16]]
    out["recheck_regions"] = [item["region"] for item in out["recheck_candidates"]]
    out["recheck_total"] = len(pending)
    return out
