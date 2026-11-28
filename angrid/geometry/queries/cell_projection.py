"""Project posed cell selections onto a common world coordinate plane."""

from fractions import Fraction
from itertools import chain

from ...core.errors import WorldError
from ...core.rotation import rotation_matrix, valid_axes
from ...core.validation import finite_number
from ..assets.voxel_assets import _decode_morton


def projection_frame(tree, pose, axes):
    """Map the two projected world axes back to signed local lattice directions."""
    rotation, translation = pose
    if not valid_axes(rotation) or len(translation) != 3 or not all(map(finite_number, translation)):
        raise WorldError("footprint comparison requires a valid rigid pose")
    matrix = rotation_matrix(rotation)
    mapping, origins = [], []
    for world_axis in axes:
        row = matrix[world_axis]
        nonzero = [i for i, c in enumerate(row) if c != 0]
        if len(nonzero) != 1 or abs(row[nonzero[0]]) != 1:
            raise WorldError("footprint comparison requires both plane axes aligned with the part grid")
        local_axis = nonzero[0]
        sign = int(row[local_axis])
        mapping.append((local_axis, sign))
        origins.append(Fraction(translation[world_axis]) + sign * Fraction(tree["origin_m"][local_axis]))
    pitch = Fraction(tree["root_size_m"]) / (1 << tree["max_depth"])
    return mapping, origins, pitch


def project_material_rectangles(tree, walk, frame, scale):
    """Return inner and outer cell covers as rectangles on a shared integer scale."""
    mapping, origins, pitch = frame
    offsets = [int(value * scale) for value in origins]
    pitch_ticks = int(pitch * scale)
    inner, outer = set(), set()
    for cell in chain(walk["cells"], walk["frontier"]):
        state = cell.get("state", "unknown")
        if state == "empty":
            continue
        if state not in ("solid", "boundary", "unknown", "mixed"):
            raise WorldError(f"unexpected projected cell state: {state}")
        depth = cell["depth"]
        indices = _decode_morton(cell["morton"], depth)
        width = pitch_ticks << (tree["max_depth"] - depth)
        # After a reflected axis, the low corner is the original high endpoint.
        x, y = (offset + (indices[i] if sign == 1 else -indices[i] - 1) * width
                for (i, sign), offset in zip(mapping, offsets))
        rect = (x, y, x + width, y + width)
        outer.add(rect)
        if state == "solid":
            inner.add(rect)
    return inner, outer
