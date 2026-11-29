"""Validate metre-based Z-up worlds and resolve their assembly poses."""

import json
import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile

from .errors import WorldError
from .validation import finite_number
from .rotation import (IDENTITY, compose_axes, is_lattice_rotation, rotate_bounds, rotate_cube_corner,
                       rotate_vector, stored_axes, valid_axes)

DEFAULT_CELL_SIZE_M = 0.1


def new_world():
    """Start a fresh metre-based world at the current default grid width."""
    return {"format_version": 1, "version": 0, "parent_version": None, "unit": "m",
            "up_axis": "Z", "cell_size_m": DEFAULT_CELL_SIZE_M, "entities": []}


def cell_corner_m(world, entity):
    """Map the lower corner of an entity's local cube to world coordinates."""
    if entity.get("kind") == "assembly":
        raise WorldError("an assembly has no cube corner")
    axes, translation = entity.get("rotation_axes", IDENTITY), entity["translation_m"]
    if entity.get("parent_id") is not None:
        axes, translation = world_poses(world)[entity["id"]]
    return _geometry_corner(world, entity, axes, translation)


def _geometry_corner(world, entity, axes, translation):
    if entity.get("geometry_ref"):
        return tuple(translation)
    size = world["cell_size_m"]
    return tuple(i * size + t for i, t in zip(rotate_cube_corner(axes, entity["local_cell"], 1), translation))


def placed_bounds(bounds, axes, translation):
    """World AABB of a local box under a cube-preserving pose, including degenerate boxes."""
    low, high = rotate_bounds(axes, bounds["min"], bounds["max"])
    return {"min": [x + t for x, t in zip(low, translation)],
            "max": [x + t for x, t in zip(high, translation)]}


def cube_local_bounds_m(world, entity):
    """Bounds in the local grid frame, before applying the entity's translation."""
    size = world["cell_size_m"]
    lower = [index * size for index in entity["local_cell"]]
    return {"min": lower, "max": [value + size for value in lower]}


def validate_world(world):
    world_poses(world)


def world_translations(world):
    return {name: shift for name, (_, shift) in world_poses(world).items()}


def world_poses(world):
    """Validate the snapshot and compose parent-local rigid poses down each subtree."""
    if not isinstance(world, dict):
        raise WorldError("world must be an object")
    if type(world.get("format_version")) is not int or world["format_version"] not in (1, 2, 3, 4, 5):
        raise WorldError("expected world format_version 1 through 5")
    if world.get("unit") != "m" or world.get("up_axis") != "Z":
        raise WorldError("expected metres (m) and Z up")
    size = world.get("cell_size_m")
    if not finite_number(size) or size <= 0:
        raise WorldError("cell_size_m must be finite and positive")
    version = world.get("version")
    if type(version) is not int or version < 0 or "parent_version" not in world:
        raise WorldError("expected a non-negative version and a parent_version")
    parent = world["parent_version"]
    if version == 0:
        if parent is not None:
            raise WorldError("initial version must have a null parent")
    elif type(parent) is not int or not 0 <= parent < version:
        raise WorldError("parent_version must precede version")
    if not isinstance(world.get("entities"), list):
        raise WorldError("entities must be an array")

    nodes = {}
    children = {}
    for entity in world["entities"]:
        if not isinstance(entity, dict):
            raise WorldError("entity must be an object")
        entity_id = entity.get("id")
        if not isinstance(entity_id, str) or not entity_id.strip() or entity_id in nodes:
            raise WorldError(f"expected a unique non-empty entity id, got {entity_id!r}")
        nodes[entity_id] = entity
        parent_id = entity.get("parent_id")
        assembly = entity.get("kind") == "assembly"
        if (parent_id is not None or assembly) and world["format_version"] < 3:
            raise WorldError(f"{entity_id}: assembly nodes and parents require world format_version 3")
        if parent_id is not None and (not isinstance(parent_id, str) or not parent_id.strip()):
            raise WorldError(f"{entity_id}: parent_id must be an entity ID or null")
        children.setdefault(parent_id, []).append(entity)
        geometry_version = entity.get("geometry_version")
        if type(geometry_version) is not int or geometry_version < 0:
            raise WorldError(f"{entity_id}: expected a non-negative geometry_version")
        cell = entity.get("local_cell")
        if not isinstance(cell, list) or len(cell) != 3 or any(type(i) is not int for i in cell):
            raise WorldError(f"{entity_id}: local_cell must contain three integers")
        shift = entity.get("translation_m")
        if not isinstance(shift, list) or len(shift) != 3 or not all(map(finite_number, shift)):
            raise WorldError(f"{entity_id}: translation_m must contain three finite numbers")
        if "rotation_axes" in entity:
            axes = entity["rotation_axes"]
            if not valid_axes(axes) or world["format_version"] < (4 if is_lattice_rotation(axes) else 5):
                raise WorldError(f"{entity_id}: rotation_axes requires signed axes in v4+ or a proper rotation matrix in v5+")
        geometry_ref = entity.get("geometry_ref")
        if assembly and (geometry_ref is not None or entity.get("local_bounds_m") is not None or cell != [0, 0, 0]):
            raise WorldError(f"{entity_id}: an assembly has no local geometry")
        if geometry_ref is not None:
            if (world["format_version"] < 2 or not isinstance(geometry_ref, str)
                    or not re.fullmatch(r"sha256:[0-9a-f]{64}", geometry_ref)):
                raise WorldError(f"{entity_id}: geometry_ref requires world format_version 2 and a content hash")
            if cell != [0, 0, 0]:
                raise WorldError(f"{entity_id}: model instances use their asset origin and a zero local_cell")
            bounds = entity.get("local_bounds_m")
            if not isinstance(bounds, dict):
                raise WorldError(f"{entity_id}: geometry entity requires local_bounds_m")
            minimum, maximum = bounds.get("min"), bounds.get("max")
            if (not isinstance(minimum, list) or len(minimum) != 3
                    or not isinstance(maximum, list) or len(maximum) != 3
                    or not all(map(finite_number, minimum + maximum))
                    or any(low >= high for low, high in zip(minimum, maximum))):
                raise WorldError(f"{entity_id}: local_bounds_m must be three positive finite spans")
    missing = children.keys() - nodes.keys() - {None}
    if missing:
        raise WorldError(f"unknown parent_id: {sorted(missing)[0]}")

    poses = {}
    pending = list(children.get(None, ()))
    while pending:
        entity = pending.pop()
        entity_id = entity["id"]
        parent_id = entity.get("parent_id")
        try:
            shift = tuple(entity["translation_m"])
            axes = tuple(entity.get("rotation_axes", IDENTITY))
            if parent_id is not None:
                parent_axes, parent_shift = poses[parent_id]
                shift = tuple(a + b for a, b in zip(parent_shift, rotate_vector(parent_axes, shift)))
                axes = compose_axes(parent_axes, axes)
            if not all(map(finite_number, shift)):
                raise WorldError(f"{entity_id}: world translation overflows")
            if entity.get("kind") != "assembly":
                if not all(map(finite_number, _geometry_corner(world, entity, axes, shift))):
                    raise WorldError(f"{entity_id}: coordinates overflow")
            if entity.get("geometry_ref") or (entity.get("kind") != "assembly" and not is_lattice_rotation(axes)):
                local = entity.get("local_bounds_m") or cube_local_bounds_m(world, entity)
                bounds = placed_bounds(local, axes, shift)
                if not all(finite_number(value) for endpoint in bounds.values() for value in endpoint):
                    raise WorldError(f"{entity_id}: translated model bounds overflow")
        except OverflowError as exc:
            raise WorldError(f"{entity_id}: coordinates overflow") from exc
        poses[entity_id] = axes, shift
        pending.extend(children.get(entity_id, ()))
    if len(poses) != len(nodes):
        raise WorldError("cycle in assembly parent links")
    return poses


def geometry_world(world):
    """Resolve to geometry-only entities. Primitive cubes can express any quarter-turn on their grid."""
    poses = world_poses(world)
    if world["format_version"] < 3:
        return world
    entities = []
    for entity in world["entities"]:
        if entity.get("kind") == "assembly":
            continue
        axes, shift = poses[entity["id"]]
        resolved = {**entity, "translation_m": list(shift)}
        resolved.pop("parent_id", None)
        resolved.pop("rotation_axes", None)
        if axes != IDENTITY:
            if entity.get("geometry_ref") or not is_lattice_rotation(axes):
                resolved["rotation_axes"] = stored_axes(axes)
            else:
                resolved["local_cell"] = list(rotate_cube_corner(axes, entity["local_cell"], 1))
        entities.append(resolved)
    return {**world, "format_version": world["format_version"] if world["format_version"] >= 4 else 2, "entities": entities}


def require_entity(world, entity_id):
    if not isinstance(entity_id, str) or not entity_id.strip():
        raise WorldError("entity IDs must be non-empty strings")
    for entity in world["entities"]:
        if entity["id"] == entity_id:
            return entity
    raise WorldError(f"unknown entity ID: {entity_id}")


def subtree_entity_ids(world, ids):
    """Return the selected nodes and all their descendants once. World must be validated."""
    if not isinstance(ids, (list, tuple)) or not all(isinstance(i, str) for i in ids):
        raise WorldError("ids must be an array of entity IDs")
    nodes = {entity["id"] for entity in world["entities"]}
    missing = set(ids) - nodes
    if missing:
        raise WorldError(f"unknown entity IDs: {sorted(missing)}")
    children = {}
    for entity in world["entities"]:
        children.setdefault(entity.get("parent_id"), []).append(entity["id"])
    covered = set()
    pending = list(ids)
    while pending:
        current = pending.pop()
        if current not in covered:
            covered.add(current)
            pending.extend(children.get(current, ()))
    return covered


def geometry_entity_ids(world, ids=None):
    """Expand selected assembly/member IDs to unique geometry IDs in stored order."""
    validate_world(world)
    covered = subtree_entity_ids(world, ids) if ids is not None else None
    return [e["id"] for e in world["entities"] if e.get("kind") != "assembly"
            and (covered is None or e["id"] in covered)]


def assembly_members(world, entity_id=None):
    """List the direct children of a node, or the roots when entity_id is omitted."""
    poses = world_poses(world)
    if entity_id is not None and (not isinstance(entity_id, str) or entity_id not in poses):
        raise WorldError("unknown assembly or entity ID")
    children = []
    for entity in world["entities"]:
        if entity.get("parent_id") != entity_id:
            continue
        kind = "model" if entity.get("geometry_ref") else entity.get("kind", "cube")
        children.append({"id": entity["id"], "kind": kind, "parent_id": entity_id,
                         "translation_m": list(entity["translation_m"]),
                         "world_translation_m": list(poses[entity["id"]][1]),
                         **({"rotation_axes": list(entity.get("rotation_axes", IDENTITY)),
                             "world_rotation_axes": list(poses[entity["id"]][0])} if world["format_version"] >= 4 else {}),
                         **({"geometry_ref": entity["geometry_ref"]} if entity.get("geometry_ref") else {})})
    return {"entity_id": entity_id, "children": children}


def read_json(path):
    with Path(path).open(encoding="utf-8-sig") as stream:
        return json.load(stream)


def write_json(path, value):
    """Replace the destination only after the entire JSON document is written."""
    path = Path(path)
    stream = NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8",
                                newline="\n")
    temp = Path(stream.name)
    try:
        with stream:
            json.dump(value, stream, ensure_ascii=False, allow_nan=False, indent=2)
            stream.write("\n")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def load_world(path):
    world = read_json(path)
    validate_world(world)
    return world


def save_world(path, world):
    validate_world(world)
    write_json(path, world)
