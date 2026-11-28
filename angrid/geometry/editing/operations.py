"""Deterministic edits and selections on world snapshots."""

from copy import deepcopy
from fractions import Fraction
import math

from ...core.rotation import IDENTITY, axis_angle_rotation, compose_axes, inverse_axes, is_lattice_rotation, rotate_vector, stored_axes
from ...core.errors import WorldError
from ...core.validation import finite_number
from ...core.world import (cube_local_bounds_m, geometry_world, placed_bounds, subtree_entity_ids,
                           validate_world, world_poses)


MAX_BATCH_INSTANCES = 256


class WorldVersionConflict(WorldError):
    """The requested starting world version differs from the current version."""


def _check_base(world, base_version):
    validate_world(world)
    if type(base_version) is not int or world["version"] != base_version:
        raise WorldVersionConflict("base_version does not match the current version")


def _commit(world, entities):
    result = {**world, "version": world["version"] + 1,
              "parent_version": world["version"], "entities": entities}
    validate_world(result)
    return result


def generate_stack(world, base_version, size=3):
    _check_base(world, base_version)
    if world["entities"] or type(size) is not int or size < 1:
        raise WorldError("generate_stack requires an empty world and a positive integer size")
    entities = []
    for z in range(size):
        for y in range(size):
            for x in range(size):
                entities.append({"id": f"cube-{x}-{y}-{z}", "geometry_version": 0,
                                 "local_cell": [0, 0, 0], "translation_m":
                                 [i * world["cell_size_m"] for i in (x, y, z)]})
    return _commit(world, entities)


def select_top(world, asset_loader=None):
    world = geometry_world(world)
    heights = {}
    for entity in world["entities"]:
        axes = entity.get("rotation_axes", IDENTITY)
        bounds = entity.get("local_bounds_m") or cube_local_bounds_m(world, entity)
        if entity.get("geometry_ref") and not is_lattice_rotation(axes):
            from ..queries.geometry_inspection import occupied_asset_bounds
            if asset_loader is None:
                raise WorldError("select_top needs the geometry asset to locate the highest tilted cell")
            bounds = occupied_asset_bounds(asset_loader(entity["geometry_ref"])["parts"], axes)
            if bounds is None:
                continue
            axes = IDENTITY
        box = placed_bounds(bounds, axes, entity["translation_m"])
        heights[entity["id"]] = box["max"][2]
    if not heights:
        return []
    top = max(heights.values())
    return [entity_id for entity_id, height in heights.items() if height == top]


def select_ids(world, ids):
    validate_world(world)
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        raise WorldError("ids must be an array of entity IDs")
    if len(ids) != len(set(ids)):
        raise WorldError("duplicate entity ID in selection")
    missing = set(ids).difference(e["id"] for e in world["entities"])
    if missing:
        raise WorldError(f"unknown entity IDs: {sorted(missing)}")
    return ids.copy()


def translate(world, base_version, ids, delta, unit):
    _check_base(world, base_version)
    selected = set(select_ids(world, ids))
    if not selected:
        raise WorldError("translation requires at least one entity ID")
    if unit != world["unit"] or not isinstance(delta, list) or len(delta) != 3:
        raise WorldError("translation requires a three-component displacement in metres")
    if not all(map(finite_number, delta)):
        raise WorldError("displacement must be finite")
    covered = subtree_entity_ids(world, ids)
    poses = world_poses(world)
    entities = deepcopy(world["entities"])
    for entity in entities:
        if entity["id"] in selected and entity.get("parent_id") not in covered:
            parent_axes, _ = poses.get(entity.get("parent_id"), (IDENTITY, (0, 0, 0)))
            local_delta = rotate_vector(inverse_axes(parent_axes), delta)
            entity["translation_m"] = [a + b for a, b in zip(entity["translation_m"], local_delta)]
    return _commit(world, entities)


def _set_rotation(entity, axes):
    if axes == IDENTITY:
        entity.pop("rotation_axes", None)
    else:
        entity["rotation_axes"] = stored_axes(axes)


def parent_local_pose(axes, position, parent_pose):
    """Express a world pose in the parent's frame and verify the origin round trip."""
    parent_axes, parent_position = parent_pose
    inverse = inverse_axes(parent_axes)
    delta = tuple(before - origin for before, origin in zip(position, parent_position))
    translation = list(rotate_vector(inverse, delta))
    restored_delta = rotate_vector(parent_axes, translation)
    for axis, before in enumerate(position):
        restored = parent_position[axis] + restored_delta[axis]
        tolerance = 4 * math.ulp(before)
        if not is_lattice_rotation(parent_axes):
            # Matrix products mix components and introduce roundoff near zero.
            tolerance = max(tolerance, 32 * math.ulp(1.0))
        if not finite_number(restored) or abs(restored - before) > tolerance:
            raise WorldError("world position cannot be preserved at this parent's coordinate precision")
    return compose_axes(inverse, axes), translation


def rotate(world, base_version, ids, pivot_m, axis, angle_deg):
    """Rotate selected subtrees about an oriented line through a world-space pivot."""
    _check_base(world, base_version)
    selected = set(select_ids(world, ids))
    if not selected:
        raise WorldError("rotation requires at least one entity ID")
    if not isinstance(pivot_m, list) or len(pivot_m) != 3 or not all(map(finite_number, pivot_m)):
        raise WorldError("pivot_m must contain three finite world coordinates in metres")
    turn = axis_angle_rotation(axis, angle_deg)
    if turn == IDENTITY:
        return world

    axis_vector = [int(axis == name) for name in "xyz"] if isinstance(axis, str) else axis
    direction = tuple(map(Fraction, axis_vector))
    norm_squared = sum(v * v for v in direction)
    covered = subtree_entity_ids(world, ids)
    poses = world_poses(world)
    entities = deepcopy(world["entities"])
    for entity in entities:
        parent_id = entity.get("parent_id")
        if entity["id"] not in selected or parent_id in covered:
            continue
        parent_axes, origin = poses.get(parent_id, (IDENTITY, (0, 0, 0)))
        inverse = inverse_axes(parent_axes)
        local_turn = compose_axes(inverse, compose_axes(turn, parent_axes))
        # Only the displacement perpendicular to the axis rotates. Project in exact
        # arithmetic before multiplying by rounded matrix entries, so distant points
        # on the same axis describe the same motion even for oblique directions.
        local = tuple(map(Fraction, entity["translation_m"]))
        offset = rotate_vector(parent_axes, local)
        from_pivot = tuple(t + Fraction(o) - Fraction(p) for t, o, p in zip(offset, origin, pivot_m))
        along = sum(t * d for t, d in zip(from_pivot, direction)) / norm_squared
        radial = tuple(t - along * d for t, d in zip(from_pivot, direction))
        world_delta = tuple(r - t for r, t in zip(rotate_vector(turn, radial), radial))
        local_delta = rotate_vector(inverse, world_delta)
        try:
            entity["translation_m"] = [float(t + d) for t, d in zip(local, local_delta)]
        except OverflowError as exc:
            raise WorldError("rotated translation exceeds finite world coordinates") from exc
        _set_rotation(entity, compose_axes(local_turn, entity.get("rotation_axes", IDENTITY)))
    version = max(world["format_version"], 4 if is_lattice_rotation(turn) else 5)
    return _commit({**world, "format_version": version}, entities)


def create_assembly(world, base_version, entity_id, translation_m=None, parent_id=None):
    """Create a geometry-free assembly with a stable ID and a parent-local origin."""
    _check_base(world, base_version)
    shift = [0, 0, 0] if translation_m is None else deepcopy(translation_m)
    node = {"id": entity_id, "kind": "assembly", "geometry_version": 0,
            "local_cell": [0, 0, 0], "translation_m": shift}
    if parent_id is not None:
        node["parent_id"] = parent_id
    return _commit({**world, "format_version": max(3, world["format_version"])}, [*deepcopy(world["entities"]), node])


def reparent_entity(world, base_version, entity_id, parent_id, keep_world=True):
    """Attach a member or subassembly to a parent. A null parent moves it to the root."""
    _check_base(world, base_version)
    poses = world_poses(world)
    if not isinstance(entity_id, str) or entity_id not in poses:
        raise WorldError("unknown entity_id")
    if parent_id is not None and (not isinstance(parent_id, str) or parent_id not in poses):
        raise WorldError("unknown parent_id")
    if type(keep_world) is not bool:
        raise WorldError("keep_world must be a boolean")
    entities = deepcopy(world["entities"])
    entity = next(node for node in entities if node["id"] == entity_id)
    if entity.get("parent_id") == parent_id:
        return world
    if parent_id is None:
        entity.pop("parent_id", None)
    else:
        entity["parent_id"] = parent_id
    if keep_world:
        parent_pose = poses.get(parent_id, (IDENTITY, (0, 0, 0)))
        axes, entity["translation_m"] = parent_local_pose(*poses[entity_id], parent_pose)
        _set_rotation(entity, axes)
    return _commit({**world, "format_version": max(3, world["format_version"])}, entities)
