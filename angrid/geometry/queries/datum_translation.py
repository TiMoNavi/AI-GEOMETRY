"""Intersect signed point-to-plane tolerance bands along one world direction."""

from dataclasses import dataclass
from fractions import Fraction
import math
import struct
import sys

from ...core.errors import WorldError
from ...core.rotation import rotate_vector
from ...core.validation import finite_number
from .datum_frames import _pose, datum_in_frame


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def _sign(x):
    return (x > 0) - (x < 0)


def _radical_sign(a, b, square):
    """Exact sign of a + b sqrt(square), including cancellation."""
    if not a or not b or _sign(a) == _sign(b):
        return _sign(a) or _sign(b)
    return _sign(a) * _sign(a * a - b * b * square)


@dataclass(frozen=True)
class _Bound:
    """An exact line parameter a + b sqrt(square), in multiples of the raw direction."""
    a: Fraction
    b: Fraction
    square: Fraction

    def compare(self, other):
        a = self.a - other.a
        if self.square == other.square:
            return _radical_sign(a, self.b - other.b, self.square)
        left = _radical_sign(a, self.b, self.square)
        right = _sign(other.b)
        if left != right or not left:
            return _sign(left - right)
        # Both quantities have the same sign; squaring removes the other radical.
        constant = a * a + self.b**2 * self.square - other.b**2 * other.square
        return left * _radical_sign(constant, 2 * a * self.b, self.square)


def _travel(value, direction_square):
    # A distance t along a unit vector is t/sqrt(d.d) multiples of the raw vector.
    return _Bound(0, Fraction(value) / direction_square, direction_square)


def _float_bracket(bound, direction_square):
    """Find adjacent binary64 travel values enclosing an algebraic endpoint."""
    max_key = 0x7fefffffffffffff
    lo, hi = -max_key, max_key
    below, above = -math.inf, math.inf
    while lo <= hi:
        key = (lo + hi) // 2
        magnitude = struct.unpack(">d", struct.pack(">Q", abs(key)))[0]
        value = -magnitude if key < 0 else magnitude
        order = bound.compare(_travel(value, direction_square))
        if order == 0:
            return value, value
        if order > 0:
            below, lo = value, key + 1
        else:
            above, hi = value, key - 1
    return below, above


def _constraint(entry, moving_pose, fixed_pose, fixed_axes, direction, tolerance):
    if (not isinstance(entry, dict) or not {"point_m", "plane"} <= entry.keys()
            or entry.keys() - {"plane", "point_m", "target_offset_m"}):
        raise WorldError("each constraint requires point_m, plane and optional target_offset_m")
    target = entry.get("target_offset_m", 0)
    if not finite_number(target):
        raise WorldError("target_offset_m must be finite")
    point = datum_in_frame({"kind": "point", "point_m": entry["point_m"]}, moving_pose, fixed_pose)["point_m"]
    plane = datum_in_frame(entry["plane"], None, None)
    if plane["kind"] != "plane":
        raise WorldError("constraint plane requires a plane datum")
    # Use the input normal ratios. Rounding each normalized component could turn
    # exact tangency into a small nonzero sensitivity and a spurious long move.
    normal = tuple(map(Fraction, entry["plane"]["normal"]))
    normal_world = rotate_vector(fixed_axes, normal)
    square = _dot(normal, normal)
    initial = _dot(normal, (a - b for a, b in zip(point, plane["point_m"])))
    slope = _dot(normal_world, direction)
    low, high = Fraction(target) - tolerance, Fraction(target) + tolerance
    evidence = (initial, normal_world, square, low, high)
    if slope == 0:
        constant_valid = _radical_sign(initial, -low, square) >= 0 and _radical_sign(initial, -high, square) <= 0
        return evidence, None, None, "unrestricted" if constant_valid else "infeasible"
    lower = _Bound(-initial / slope, low / slope, square)
    upper = _Bound(-initial / slope, high / slope, square)
    if slope < 0:
        lower, upper = upper, lower
    return evidence, lower, upper, "bounded"


def _verified(equations, displacement):
    vector = list(map(Fraction, displacement))
    for initial, normal, square, low, high in equations:
        projected = initial + _dot(normal, vector)
        if _radical_sign(projected, -low, square) < 0 or _radical_sign(projected, -high, square) > 0:
            return False
    return True


def _candidates(lower, upper):
    nearest = max(lower, min(upper, 0.0))
    yield nearest
    for endpoint in sorted({lower, upper} - {nearest}, key=abs):
        travel = nearest
        for _ in range(15):
            travel = math.nextafter(travel, endpoint)
            yield travel
            if travel == endpoint:
                break
        else:
            # Component or scene-coordinate rounding can fail near the boundary.
            yield float((Fraction(nearest) + Fraction(endpoint)) / 2)
            yield endpoint


def solve_translation(constraints, direction_world, *, moving_pose, fixed_pose, fixed_world_pose,
                      tolerance_m, travel_range_m=None, verify_candidate=None):
    """Solve closed signed-offset inequalities and verify the delivered world vector."""
    if not isinstance(constraints, (list, tuple)) or not 1 <= len(constraints) <= 64:
        raise WorldError("constraints must contain between 1 and 64 point-plane constraints")
    if not finite_number(tolerance_m) or tolerance_m < 0:
        raise WorldError("tolerance_m must be finite and nonnegative")
    if travel_range_m is not None and (not isinstance(travel_range_m, (list, tuple)) or len(travel_range_m) != 2
            or not all(map(finite_number, travel_range_m)) or travel_range_m[0] > travel_range_m[1]):
        raise WorldError("travel_range_m must be a finite closed ordered interval")
    datum_in_frame({"kind": "direction", "direction": direction_world}, None, None)
    direction = tuple(map(Fraction, direction_world))
    direction_square = _dot(direction, direction)
    # Keep a normalized component smaller than binary64 until scaled by the
    # actual travel, when its final displacement may become representable.
    scale = max(map(abs, direction))
    scaled_square = direction_square / (scale * scale)
    norm_bits = math.isqrt((scaled_square.numerator << 320) // scaled_square.denominator)
    direction_length = scale * Fraction(norm_bits, 1 << 160)
    fixed_axes, _ = _pose(fixed_world_pose)
    lower = upper = lower_index = upper_index = None
    if travel_range_m is not None:
        lower, upper = (_travel(v, direction_square) for v in travel_range_m)
    equations, rows, conflicts = [], [], []
    for index, entry in enumerate(constraints):
        traits, start, end, state = _constraint(entry, moving_pose, fixed_pose, fixed_axes, direction,
                                               Fraction(tolerance_m))
        equations.append(traits)
        rows.append({"constraint_index": index, "restriction": state})
        if state == "infeasible":
            conflicts.append(index)
        if start is not None and (lower is None or start.compare(lower) > 0):
            lower, lower_index = start, index
        if end is not None and (upper is None or end.compare(upper) < 0):
            upper, upper_index = end, index

    result = {"solution_status": "infeasible", "travel_interval_m": None, "signed_travel_m": None,
              "translation_world_m": None, "constraint_results": rows, "conflicting_constraint_indices": conflicts,
              "travel_range_conflict": False, "method": "closed_signed_offset_band_intersection"}
    if conflicts:
        return {**result, "stop_reason": "unsatisfied_tangent_constraint"}
    if lower is not None and upper is not None and lower.compare(upper) > 0:
        indices = (lower_index, upper_index)
        return {**result, "stop_reason": "disjoint_travel_intervals",
                "conflicting_constraint_indices": sorted(i for i in indices if i is not None),
                "travel_range_conflict": None in indices}
    lower_out, lower_in = _float_bracket(lower, direction_square) if lower is not None else (None, -sys.float_info.max)
    upper_in, upper_out = _float_bracket(upper, direction_square) if upper is not None else (sys.float_info.max, None)
    result["solution_status"] = "unresolved"
    interval, bound_status = [], []
    for outside, inside in ((lower_out, lower_in), (upper_out, upper_in)):
        if outside is None:
            status = "unbounded"
        elif math.isfinite(outside) and math.isfinite(inside):
            status = "finite"
        else:
            status = "finite_outside_numeric_range"
        interval.append(outside if status == "finite" else None)
        bound_status.append(status)
    result.update(travel_interval_m=interval, travel_bound_status=bound_status)
    if lower_in <= upper_in:
        for travel in _candidates(lower_in, upper_in):
            multiplier = Fraction(travel) / direction_length
            displacement = [float(multiplier * component) for component in direction]
            if _verified(equations, displacement):
                if verify_candidate is not None:
                    preview = verify_candidate(displacement)
                    result["preview"] = preview
                    if not preview["verified"]:
                        continue
                return {**result, "solution_status": "feasible", "stop_reason": "verified_translation",
                        "signed_travel_m": travel, "translation_world_m": displacement}
    reason = result.get("preview", {}).get("reason") or "no_verified_representable_candidate"
    return {**result, "stop_reason": reason}
