"""Residuals between declared analytic points, directions, infinite axes and planes."""

from fractions import Fraction
import math

from ...core.errors import WorldError
from ...core.validation import finite_number
from .datum_frames import datum_in_frame


DATUM_RELATIONS = ("coincident_points", "parallel", "perpendicular", "coplanar", "coaxial", "point_plane_offset")


def _finite(value):
    try:
        number = float(value)
    except OverflowError as exc:
        raise WorldError("datum residual or witness exceeds the finite numeric range") from exc
    if not math.isfinite(number):
        raise WorldError("datum residual or witness exceeds the finite numeric range")
    return number


def _orientation(datum):
    return datum["normal"] if datum["kind"] == "plane" else datum["direction"]


def _dot(first, second):
    return sum(a * b for a, b in zip(first, second))


def _angular_residual(first, second, perpendicular):
    a = list(map(Fraction, _orientation(first)))
    b = list(map(Fraction, _orientation(second)))
    cross = (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])
    sine, cosine = math.hypot(*cross), abs(_dot(a, b))
    line_plane = (first["kind"] == "plane") != (second["kind"] == "plane")
    # Use atan2 in both orders to preserve small departures from either relation.
    angle = math.atan2(cosine, sine) if perpendicular != line_plane else math.atan2(sine, cosine)
    return math.degrees(angle)


def _project_anchor(anchor, datum, target_offset_m=None):
    # Exact differences and projection keep small transverse offsets even when
    # the two anchors are separated by a very large distance along a datum.
    origin = datum["point_m"]
    orientation = list(map(Fraction, _orientation(datum)))
    delta = [a - b for a, b in zip(anchor, origin)]
    parameter = _dot(delta, orientation) / _dot(orientation, orientation)
    along = [parameter * d for d in orientation]
    if datum["kind"] == "plane":
        displacement = along
    else:
        displacement = [d - a for d, a in zip(delta, along)]
    distance = _finite(math.hypot(*map(_finite, displacement)))
    witness = {
        "anchor_m": list(map(_finite, anchor)),
        "projected_point_m": [_finite(a - d) for a, d in zip(anchor, displacement)],
        "distance_m": distance,
    }
    if datum["kind"] == "plane":
        witness["signed_offset_m"] = -distance if parameter < 0 else distance
    if target_offset_m is not None:
        measured = witness["signed_offset_m"]
        if target_offset_m and (target_offset_m > 0) == (parameter > 0):
            # Rationalize |measured| - |target| so a nearly equal, large
            # target cannot erase a small residual when measured is rounded.
            target = Fraction(target_offset_m)
            difference = (_dot(displacement, displacement) - target * target) / (Fraction(distance) + abs(target))
            error = difference if target > 0 else -difference
        else:
            error = Fraction(measured) - Fraction(target_offset_m)
        witness["signed_residual_m"] = _finite(error)
    return witness


def measure_constraint(first, second, relation, target_offset_m=0.0, *, first_pose=None, second_pose=None):
    """Express both declared datums in the second frame and measure their residuals.

    A point-plane offset is positive on the side indicated by the second datum's
    normal. Coaxial and coplanar relations report both the angle and the maximum
    distance of either anchor to the opposite datum. For tilted datums that
    positional term is local to the supplied anchors.
    """
    if relation not in DATUM_RELATIONS:
        raise WorldError(f"unsupported datum constraint relation: {relation}")
    if not finite_number(target_offset_m):
        raise WorldError("target_offset_m must be finite")
    if relation != "point_plane_offset" and target_offset_m != 0:
        raise WorldError("nonzero target_offset_m requires point_plane_offset")
    first = datum_in_frame(first, first_pose, second_pose)
    second = datum_in_frame(second, None, None)
    kinds = first["kind"], second["kind"]
    required = {"coincident_points": ("point", "point"), "coplanar": ("plane", "plane"),
                "coaxial": ("axis", "axis"), "point_plane_offset": ("point", "plane")}
    if relation in required and kinds != required[relation]:
        raise WorldError(f"{relation} requires {required[relation][0]} then {required[relation][1]}")
    result = {"relation": relation, "evidence_basis": "declared_analytic_datums"}
    if relation == "coincident_points":
        a, b = first["point_m"], second["point_m"]
        delta = [_finite(x - y) for x, y in zip(a, b)]
        result.update(distance_residual_m=_finite(math.hypot(*delta)),
                      witness={"first_point_m": list(map(_finite, a)), "second_point_m": list(map(_finite, b))})
    elif relation == "point_plane_offset":
        witness = _project_anchor(first["point_m"], second, target_offset_m)
        witness["plane_normal"] = second["normal"]
        measured = witness["signed_offset_m"]
        error = witness.pop("signed_residual_m")
        result.update(signed_offset_m=measured, target_offset_m=target_offset_m, signed_residual_m=error,
                      distance_residual_m=abs(error), witness=witness)
    else:
        if "point" in kinds:
            raise WorldError(f"{relation} requires oriented datums")
        witness = {"first_orientation": _orientation(first), "second_orientation": _orientation(second)}
        result.update(angle_residual_deg=_angular_residual(first, second, relation == "perpendicular"),
                      witness=witness)
        if relation in ("coplanar", "coaxial"):
            forward = _project_anchor(first["point_m"], second)
            backward = _project_anchor(second["point_m"], first)
            witness.update(first_anchor_to_second=forward, second_anchor_to_first=backward)
            result.update(distance_metric="max_anchor_to_opposite_datum",
                          distance_residual_m=max(forward["distance_m"], backward["distance_m"]))
    return result
