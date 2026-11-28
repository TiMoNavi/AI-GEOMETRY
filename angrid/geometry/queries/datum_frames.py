"""Express geometric datums in another resolved rigid frame."""

from fractions import Fraction
import math

from ...core.errors import WorldError
from ...core.rotation import IDENTITY, inverse_axes, rotate_vector, rotation_matrix, valid_axes
from ...core.validation import finite_number
from ...core.world import world_poses


DATUM_FIELDS = {
    "point": ("point_m",),
    "direction": ("direction",),
    "axis": ("point_m", "direction"),
    "plane": ("point_m", "normal"),
}


def datum_frame_poses(world, source_entity_id, target_entity_id):
    """Resolve both frames relative to their nearest common ancestor, or to world."""
    ids = (source_entity_id, target_entity_id)
    poses = world_poses(world)
    for entity_id in ids:
        if entity_id is not None and (not isinstance(entity_id, str) or not entity_id.strip() or entity_id not in poses):
            raise WorldError(f"unknown datum frame entity ID: {entity_id!r}")
    if None not in ids:
        entities = {entity["id"]: entity for entity in world["entities"]}
        paths = ([], [])
        for path, entity_id in zip(paths, ids):
            while entity_id is not None:
                path.append(entity_id)
                entity_id = entities[entity_id].get("parent_id")
        common = None
        while paths[0] and paths[1] and paths[0][-1] == paths[1][-1]:
            common = paths[0].pop()
            paths[1].pop()
        if common is not None:
            # Composing below the shared frame keeps small offsets that would round
            # away if both children were first translated to a distant world origin.
            local = []
            for path in paths:
                for entity_id in path:
                    entity = entities[entity_id]
                    local.append({**entity, "parent_id": None} if entity.get("parent_id") == common else entity)
            poses = world_poses({**world, "entities": local})
            poses[common] = (IDENTITY, (0, 0, 0))
    return tuple(None if key is None else {"rotation_axes": poses[key][0], "translation_m": poses[key][1]}
                 for key in ids)


def _vector(values, name):
    if not isinstance(values, (list, tuple)) or len(values) != 3 or not all(map(finite_number, values)):
        raise WorldError(f"{name} must contain three finite numbers")
    return tuple(values)


def _pose(pose):
    if pose is None:
        return IDENTITY, (0, 0, 0)
    if not isinstance(pose, dict):
        raise WorldError("a frame pose must be a resolved entity or null for world")
    axes = pose.get("rotation_axes", IDENTITY)
    if not valid_axes(axes):
        raise WorldError("rotation_axes must be a proper rigid rotation")
    return axes, _vector(pose.get("translation_m"), "translation_m")


def _unit(vector, name):
    scale = max(map(abs, vector))
    if scale == 0:
        raise WorldError(f"{name} must be nonzero")
    scaled = [value / scale for value in vector]
    length = math.hypot(*scaled)
    return [value / length for value in scaled]


def datum_in_frame(datum, source_pose, target_pose):
    """Resolve an analytic datum, retaining exact transformed anchor coordinates."""
    kind = datum.get("kind") if isinstance(datum, dict) else None
    if not isinstance(kind, str) or kind not in DATUM_FIELDS:
        raise WorldError("datum kind must be point, direction, axis or plane")
    if set(datum) != {"kind", *DATUM_FIELDS[kind]}:
        raise WorldError(f"{kind} datum requires exactly {', '.join(DATUM_FIELDS[kind])} besides kind")
    source_axes, source_shift = _pose(source_pose)
    target_axes, target_shift = _pose(target_pose)
    world_to_target = inverse_axes(target_axes)
    same_orientation = rotation_matrix(source_axes) == rotation_matrix(target_axes)
    result = {"kind": kind}
    for field in DATUM_FIELDS[kind]:
        vector = _vector(datum[field], field)
        if field == "point_m":
            # Keep all products and differences exact until the final JSON coordinates.
            # A large shared world origin can otherwise swallow the local displacement.
            point = tuple(map(Fraction, vector))
            if not same_orientation:
                point = rotate_vector(world_to_target, rotate_vector(source_axes, point))
            delta = tuple(Fraction(a) - Fraction(b) for a, b in zip(source_shift, target_shift))
            offset = rotate_vector(world_to_target, delta)
            result[field] = [p + t for p, t in zip(point, offset)]
        else:
            direction = _unit(vector, field)
            if not same_orientation:
                direction = _unit(rotate_vector(world_to_target, rotate_vector(source_axes, direction)), field)
            result[field] = direction
    return result


def transform_datum(datum, source_pose, target_pose):
    """Return a JSON datum expressed in the target frame. None denotes world."""
    result = datum_in_frame(datum, source_pose, target_pose)
    if "point_m" in result:
        try:
            result["point_m"] = list(map(float, result["point_m"]))
        except OverflowError as exc:
            raise WorldError("transformed point_m exceeds finite coordinates") from exc
    return result
