"""Deterministic edits and selections on M1 cube snapshots."""

from copy import deepcopy

from .world import WorldError, cell_corner_m, finite_number, validate_world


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


def select_top(world):
    validate_world(world)
    heights = {
        entity["id"]: (
            entity["translation_m"][2] + entity["local_bounds_m"]["max"][2]
            if entity.get("geometry_ref") else cell_corner_m(world, entity)[2] + world["cell_size_m"]
        )
        for entity in world["entities"]
    }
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
    entities = deepcopy(world["entities"])
    for entity in entities:
        if entity["id"] in selected:
            entity["translation_m"] = [a + b for a, b in zip(entity["translation_m"], delta)]
    return _commit(world, entities)
