"""Apply and summarize versioned world records for storage and offline replay."""

from copy import deepcopy

from ..core.errors import WorldError
from ..core.world import validate_world


def step_changed(step):
    return bool(step["changes"] or step["selection_before"] != step["selection_after"])


def step_summary(step):
    return {"step": step["step"], "tool": step["tool"], "status": step["status"],
            **{key: step[key] for key in ("call_id", "tool_version") if key in step},
            "source_message": step["source_message"], "version_before": step["version_before"],
            "version_after": step["version_after"], "hit_count": len(step["hit_ids"]),
            "change_count": len(step["changes"]), "selection_count": len(step["selection_after"]),
            **({"error": step["error"]} if step["status"] == "failed" else {})}


def apply_step(world, selection, saved, index):
    if saved["step"] != index or saved["parent_step"] != (index - 1 or None):
        raise WorldError("invalid parent step")
    if saved["version_before"] != world["version"] or saved["selection_before"] != selection:
        raise WorldError("recorded starting state differs from previous step")
    version = saved["version_after"]
    changes = saved["changes"]
    if saved["status"] == "failed":
        if (not saved.get("error") or changes or saved["hit_ids"] or version != world["version"]
                or saved["selection_after"] != selection):
            raise WorldError("failed call has an invalid result")
        return world, selection
    if saved["status"] != "ok" or type(version) is not int:
        raise WorldError("invalid call result")
    if version == world["version"]:
        if changes:
            raise WorldError("world changed without a new version")
    elif version == world["version"] + 1:
        entities = {e["id"]: e for e in world["entities"]}
        changed = set()
        for change in changes:
            after = change["after"]
            entity_id = after["id"]
            if entity_id in changed or entities.get(entity_id) != change["before"]:
                raise WorldError(f"entity change conflicts with starting state: {entity_id}")
            changed.add(entity_id)
            entities[entity_id] = deepcopy(after)
        if not changed.issubset(saved["hit_ids"]):
            raise WorldError("change includes an entity absent from hit_ids")
        world = {**world, "format_version": saved.get("format_version_after", world["format_version"]),
                 "parent_version": world["version"], "version": version,
                 "entities": list(entities.values())}
        validate_world(world)
    else:
        raise WorldError("unexpected world version")
    known = {e["id"] for e in world["entities"]}
    for ids in (saved["hit_ids"], saved["selection_after"]):
        if not isinstance(ids, list) or len(ids) != len(set(ids)) or not known.issuperset(ids):
            raise WorldError("invalid recorded entity IDs")
    return world, saved["selection_after"].copy()


def replay(record, step=None):
    """Step zero restores the initial state. Selection and edits are read from the log."""
    try:
        if type(record["record_format"]) is not int or record["record_format"] != 1:
            raise WorldError("unsupported record format")
        world = deepcopy(record["initial_world"])
        validate_world(world)
        steps = record["steps"]
        if not isinstance(steps, list):
            raise WorldError("steps must be an array")
        if step is None:
            step = len(steps)
        if type(step) is not int or not 0 <= step <= len(steps):
            raise WorldError(f"step must be between 0 and {len(steps)}")
        selection = []
        for index, saved in enumerate(steps[:step], 1):
            try:
                world, selection = apply_step(world, selection, saved, index)
            except (WorldError, KeyError, TypeError) as exc:
                raise WorldError(f"step {index}: {exc}") from exc
        return world, selection
    except (KeyError, TypeError) as exc:
        raise WorldError(f"malformed record: {exc}") from exc
