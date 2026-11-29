"""Translations that align certified support intervals along a shared axis."""

from fractions import Fraction
from itertools import chain

from ...core.errors import WorldError
from ...core.rotation import rotation_matrix, valid_axes
from ...core.validation import finite_number
from ..assets.voxel_assets import _decode_morton
from .queries import _float_enclosure


def _extrema(support):
    if not isinstance(support, dict):
        raise WorldError("alignment requires min and max support intervals")
    extrema = {}
    for name in ("min", "max"):
        interval = support.get(name)
        if (not isinstance(interval, (list, tuple)) or len(interval) != 2
                or not all(map(finite_number, interval)) or interval[0] > interval[1]):
            raise WorldError(f"alignment requires a finite, ordered {name} support interval")
        extrema[name] = tuple(map(Fraction, interval))
    if extrema["min"][0] > extrema["max"][1]:
        raise WorldError("minimum and maximum support intervals are inconsistent")
    return extrema


def _enclose(lower, upper):
    return [_float_enclosure(lower)[0], _float_enclosure(upper)[1]]


def _anchor(support, mode):
    extrema = _extrema(support)
    if mode == "center":
        return tuple((a + b) / 2 for a, b in zip(extrema["min"], extrema["max"]))
    return extrema[mode]


def support_anchor_interval(support, side):
    """Return an outward-rounded metre interval for an extremum or the bounds midpoint."""
    return _enclose(*_anchor(support, side))


def align_support_intervals(moving, fixed, mode):
    """Bound the signed translation of moving needed for the named alignment.

    Both inputs express their min and max supports in the same frame and units.
    Center refers to the midpoint of the two extrema on that axis.
    """
    if mode not in ("min", "center", "max"):
        raise WorldError("alignment mode must be min, center or max")
    moving_lower, moving_upper = _anchor(moving, mode)
    fixed_lower, fixed_upper = _anchor(fixed, mode)
    return _enclose(fixed_lower - moving_upper, fixed_upper - moving_lower)


def directional_world_support(tree, walk, pose, axis):
    """Enclose extrema by projecting individual occupied cells on a world axis."""
    rotation, translation = pose
    if axis not in ("x", "y", "z") or not valid_axes(rotation):
        raise WorldError("world axis support requires a world x/y/z axis and a valid rotation")
    iw = "xyz".index(axis)
    row = tuple(map(Fraction, rotation_matrix(rotation)[iw]))
    origin = Fraction(translation[iw]) + sum(c * Fraction(o) for c, o in zip(row, tree["origin_m"]))
    # Stored binary rotation coefficients have power-of-two denominators. Scale
    # once, then all projection and extrema comparisons on the finest lattice
    # are integer operations, including negative coordinates and near-axis poses.
    denominator = max(c.denominator for c in row)
    direction = tuple(c.numerator * (denominator // c.denominator) for c in row)
    lower_corner = sum(c for c in direction if c < 0)
    upper_corner = sum(c for c in direction if c > 0)
    max_depth = tree["max_depth"]
    unit = Fraction(tree["root_size_m"]) / ((1 << max_depth) * denominator)
    inner_lo = inner_hi = outer_lo = outer_hi = None
    for cell in chain(walk["cells"], walk["frontier"]):
        state = cell.get("state", "unknown")
        if state == "empty":
            continue
        depth = cell["depth"]
        index = _decode_morton(cell["morton"], depth)
        start = sum(c * i for c, i in zip(direction, index))
        low = (start + lower_corner) << (max_depth - depth)
        high = (start + upper_corner) << (max_depth - depth)
        outer_lo = low if outer_lo is None else min(outer_lo, low)
        outer_hi = high if outer_hi is None else max(outer_hi, high)
        if state == "solid":
            inner_lo = low if inner_lo is None else min(inner_lo, low)
            inner_hi = high if inner_hi is None else max(inner_hi, high)
    if inner_lo is None:
        return None
    return {"min": _enclose(origin + unit * outer_lo, origin + unit * inner_lo),
            "max": _enclose(origin + unit * inner_hi, origin + unit * outer_hi)}
