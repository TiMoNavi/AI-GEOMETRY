"""Execute cube operations and replay their committed results offline."""

from copy import deepcopy

from .operations import generate_stack, select_ids, select_top, translate
from .world import WorldError, validate_world


class Session:
    def __init__(self, initial_world):
        validate_world(initial_world)
        self.world = deepcopy(initial_world)
        self.selection = []
        self.record = {"record_format": 1, "branch": "main",
                       "initial_world": deepcopy(initial_world), "steps": []}

    def call(self, tool, args, source_message):
        before = self.world
        step_id = len(self.record["steps"]) + 1
        step = {"step": step_id, "parent_step": step_id - 1 or None,
                "source_message": source_message, "tool": tool, "args": deepcopy(args),
                "version_before": before["version"], "version_after": before["version"],
                "selection_before": self.selection.copy(), "selection_after": self.selection.copy(),
                "hit_ids": [], "changes": [], "status": "failed"}
        try:
            world, selection, hits = self._execute(tool, args)
        except (WorldError, TypeError, KeyError) as exc:
            step["error"] = str(exc)
        else:
            original = {e["id"]: e for e in before["entities"]}
            changes = [{"before": original.get(e["id"]), "after": e} for e in world["entities"]
                       if e != original.get(e["id"])]
            step.update(status="ok", version_after=world["version"], hit_ids=hits.copy(),
                        changes=deepcopy(changes), selection_after=selection.copy())
            self.world, self.selection = world, selection
        self.record["steps"].append(step)
        return step

    def _execute(self, tool, args):
        if tool == "generate_stack":
            world = generate_stack(self.world, **args)
            return world, self.selection, [e["id"] for e in world["entities"]]
        if tool == "select_top":
            hits = select_top(self.world, **args)
            return self.world, hits, hits
        if tool == "select_ids":
            hits = select_ids(self.world, **args)
            return self.world, hits, hits
        if tool == "translate":
            world = translate(self.world, **args)
            return world, self.selection, args["ids"]
        raise WorldError(f"unknown tool: {tool}")


def run_demo(initial_world):
    session = Session(initial_world)
    message = "生成一个 3×3×3 的方块堆，选中顶层，把它向上移两格。"
    session.call("generate_stack", {"base_version": initial_world["version"], "size": 3}, message)
    session.call("select_top", {}, message)
    session.call("translate", {"base_version": session.world["version"], "ids": session.selection,
                               "unit": "m", "delta": [0, 0, 2 * initial_world["cell_size_m"]]},
                 message)
    return session.record


def _apply_step(world, selection, saved, index):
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
        world = {**world, "parent_version": world["version"], "version": version,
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
                world, selection = _apply_step(world, selection, saved, index)
            except (WorldError, KeyError, TypeError) as exc:
                raise WorldError(f"step {index}: {exc}") from exc
        return world, selection
    except (KeyError, TypeError) as exc:
        raise WorldError(f"malformed record: {exc}") from exc
