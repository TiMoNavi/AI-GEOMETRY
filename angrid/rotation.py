"""Rigid orientations: exact signed axis permutations or row-major 3x3 rotations."""

from fractions import Fraction
from functools import lru_cache
import math


IDENTITY = (1, 2, 3)
_QUARTER_TURNS = {"x": (1, -3, 2), "y": (3, 2, -1), "z": (-2, 1, 3)}


def is_lattice_rotation(axes):
    return isinstance(axes, (list, tuple)) and len(axes) == 3 and type(axes[0]) is int


def valid_axes(axes):
    if not isinstance(axes, (list, tuple)) or len(axes) != 3:
        return False
    if not is_lattice_rotation(axes):
        if any(not isinstance(row, (list, tuple)) or len(row) != 3 for row in axes):
            return False
        if any(type(v) not in (float, int) or not abs(v) <= 1 + 1e-12 for row in axes for v in row):
            return False
        a, b, c = axes
        return (all(abs(sum(x * y for x, y in zip(row, other)) - int(i == j)) < 1e-12
                    for i, row in enumerate(axes) for j, other in enumerate(axes))
                and sum(x * y for x, y in zip(_cross(a, b), c)) > 0)
    if any(type(axis) is not int for axis in axes):
        return False
    indices = [abs(axis) for axis in axes]
    if sorted(indices) != [1, 2, 3]:
        return False
    inversions = sum(indices[i] > indices[j] for i, j in ((0, 1), (0, 2), (1, 2)))
    return math.prod(axes) * (-1) ** inversions > 0


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1],
            a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0])


def _unit(vector):
    length = math.hypot(*vector)
    return tuple(value / length for value in vector)


def rotation_matrix(axes):
    if is_lattice_rotation(axes):
        return tuple(tuple((1 if a > 0 else -1) if abs(a) == j else 0 for j in (1, 2, 3)) for a in axes)
    return tuple(map(tuple, axes))


def stored_axes(axes):
    return list(axes) if is_lattice_rotation(axes) else [list(row) for row in axes]


@lru_cache(maxsize=128)
def _exact_matrix(rows):
    return tuple(tuple(map(Fraction, row)) for row in rows)


def rotate_vector(axes, xyz):
    """Rotate a vector, preserving its scalar type and precision."""
    if is_lattice_rotation(axes):
        return tuple(xyz[a - 1] if a > 0 else -xyz[-a - 1] for a in axes)
    if isinstance(xyz[0], Fraction):
        axes = _exact_matrix(tuple(map(tuple, axes)))
    return tuple(row[0] * xyz[0] + row[1] * xyz[1] + row[2] * xyz[2] for row in axes)


def compose_axes(outer, inner):
    """First apply inner, then outer."""
    if is_lattice_rotation(outer) and is_lattice_rotation(inner):
        return rotate_vector(outer, inner)
    if tuple(outer) == IDENTITY:
        return rotation_matrix(inner)
    if tuple(inner) == IDENTITY:
        return rotation_matrix(outer)
    columns = zip(*rotation_matrix(inner))
    rows = tuple(zip(*(rotate_vector(outer, c) for c in columns)))
    # Restore orthonormality after repeated edits, keeping long assembly chains rigid.
    first = _unit(rows[0])
    third = _unit(_cross(first, rows[1]))
    return first, _cross(third, first), third


def inverse_axes(axes):
    if not is_lattice_rotation(axes):
        return tuple(zip(*axes))
    inverse = [0, 0, 0]
    for i, axis in enumerate(axes, start=1):
        inverse[abs(axis) - 1] = i if axis > 0 else -i
    return tuple(inverse)


def quarter_turn_axes(axis, turns):
    """Positive turns obey the right-hand rule about the named positive axis."""
    if not isinstance(axis, str) or axis not in _QUARTER_TURNS or type(turns) is not int:
        from .world import WorldError
        raise WorldError("quarter turns require an axis x, y or z and an integer turn count")
    result = IDENTITY
    for _ in range(turns % 4):
        result = compose_axes(_QUARTER_TURNS[axis], result)
    return result


def axis_angle_rotation(axis, angle_deg):
    """Right-handed rotation about a world axis or a finite nonzero direction."""
    from .world import WorldError, finite_number
    if not finite_number(angle_deg):
        raise WorldError("angle_deg must be a finite number of degrees")
    angle = angle_deg % 360 if type(angle_deg) is int else math.remainder(angle_deg, 360)
    if isinstance(axis, str) and axis in _QUARTER_TURNS:
        direction = tuple(int(axis == name) for name in "xyz")
    elif isinstance(axis, (list, tuple)) and len(axis) == 3 and all(map(finite_number, axis)) and any(axis):
        scale = max(map(abs, axis))
        direction = tuple(v / scale for v in axis)
    else:
        raise WorldError("axis must be x, y, z or a finite nonzero three-component direction")
    if angle == 0:
        return IDENTITY
    if angle % 90 == 0 and sum(v != 0 for v in direction) == 1:
        index = next(i for i, v in enumerate(direction) if v)
        return quarter_turn_axes("xyz"[index], int(angle / 90) * (1 if direction[index] > 0 else -1))
    x, y, z = _unit(direction)
    theta = math.radians(angle)
    c, s, k = math.cos(theta), math.sin(theta), 2 * math.sin(theta / 2) ** 2
    # Rodrigues' formula, with k = 1 - cos(theta) evaluated stably near zero.
    return ((c + k*x*x, k*x*y - s*z, k*x*z + s*y),
            (k*y*x + s*z, c + k*y*y, k*y*z - s*x),
            (k*z*x - s*y, k*z*y + s*x, c + k*z*z))


def rotate_bounds(axes, low, high):
    """Map any octree node's local AABB directly to its oriented AABB."""
    if is_lattice_rotation(axes):
        return (tuple(low[a - 1] if a > 0 else -high[-a - 1] for a in axes),
                tuple(high[a - 1] if a > 0 else -low[-a - 1] for a in axes))
    if isinstance(low[0], Fraction):
        axes = _exact_matrix(tuple(map(tuple, axes)))
    return (tuple(sum(a * (lo if a >= 0 else hi) for a, lo, hi in zip(row, low, high)) for row in axes),
            tuple(sum(a * (hi if a >= 0 else lo) for a, lo, hi in zip(row, low, high)) for row in axes))


def rotate_cube_corner(axes, corner, width):
    """A reversed axis maps the far face of the local cube to its new minimum."""
    if is_lattice_rotation(axes):
        return tuple(corner[a - 1] if a > 0 else -(corner[-a - 1] + width) for a in axes)
    return rotate_bounds(axes, corner, tuple(v + width for v in corner))[0]
