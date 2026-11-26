"""Validate metre-based Z-up worlds of cubes and translated geometry instances."""

import json
import math
import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile


class WorldError(ValueError):
    """The world or requested operation violates the file format."""


def finite_number(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def cell_corner_m(world, entity):
    """Map the lower corner of an entity's local cube to world coordinates."""
    if entity.get("geometry_ref"):
        return tuple(entity["translation_m"])
    size = world["cell_size_m"]
    return tuple(i * size + t for i, t in zip(entity["local_cell"], entity["translation_m"]))


def validate_world(world):
    if not isinstance(world, dict):
        raise WorldError("world must be an object")
    if type(world.get("format_version")) is not int or world["format_version"] not in (1, 2):
        raise WorldError("expected world format_version 1 or 2")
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

    seen = set()
    for entity in world["entities"]:
        if not isinstance(entity, dict):
            raise WorldError("entity must be an object")
        entity_id = entity.get("id")
        if not isinstance(entity_id, str) or not entity_id.strip() or entity_id in seen:
            raise WorldError(f"expected a unique non-empty entity id, got {entity_id!r}")
        seen.add(entity_id)
        geometry_version = entity.get("geometry_version")
        if type(geometry_version) is not int or geometry_version < 0:
            raise WorldError(f"{entity_id}: expected a non-negative geometry_version")
        cell = entity.get("local_cell")
        if not isinstance(cell, list) or len(cell) != 3 or any(type(i) is not int for i in cell):
            raise WorldError(f"{entity_id}: local_cell must contain three integers")
        shift = entity.get("translation_m")
        if not isinstance(shift, list) or len(shift) != 3 or not all(map(finite_number, shift)):
            raise WorldError(f"{entity_id}: translation_m must contain three finite numbers")
        geometry_ref = entity.get("geometry_ref")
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
            if not all(finite_number(offset + bound) for endpoint in (minimum, maximum)
                       for offset, bound in zip(shift, endpoint)):
                raise WorldError(f"{entity_id}: translated model bounds overflow")
        try:
            corner = cell_corner_m(world, entity)
        except OverflowError as exc:
            raise WorldError(f"{entity_id}: coordinates overflow") from exc
        if not all(map(finite_number, corner)):
            raise WorldError(f"{entity_id}: coordinates overflow")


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
