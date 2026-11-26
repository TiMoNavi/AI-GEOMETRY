"""Execute cube operations, navigate editing history and replay saved results."""

from copy import deepcopy
import json
from threading import RLock
from uuid import uuid4

from .operations import WorldVersionConflict
from .tools import TOOL_REGISTRY, tool_definitions
from .world import WorldError, validate_world


class CallError(WorldError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _normalize_numbers(value, schema):
    """Integral floats and integers denote the same value at a JSON number field."""
    kind = schema.get("type")
    if kind == "number" and type(value) is float and value.is_integer():
        return int(value)
    if kind == "array" and isinstance(value, list):
        return [_normalize_numbers(item, schema["items"]) for item in value]
    if kind == "object" and isinstance(value, dict):
        properties = schema["properties"]
        return {key: _normalize_numbers(item, properties.get(key, {})) for key, item in value.items()}
    return value


def _request_key(tool, entry, tool_version, session_id, branch, args, source_message, expected_revision):
    # Keep an omitted branch as None: a retry can arrive after the first call forked.
    if entry is not None:
        args = _normalize_numbers(args, {"type": "object", "properties": entry.properties})
    request = [tool, tool_version, session_id, branch, args, source_message, expected_revision]
    try:
        key = json.dumps(request, sort_keys=True, separators=(",", ":"), allow_nan=False)
        if json.loads(key) != request:
            raise ValueError("non-JSON value")
    except (ValueError, TypeError, RecursionError) as exc:
        raise CallError("invalid_request", "keyed tool requests require finite JSON values") from exc
    return key


def _changed(step):
    return bool(step["changes"] or step["selection_before"] != step["selection_after"])


def _summary(step):
    return {"step": step["step"], "tool": step["tool"], "status": step["status"],
            **{key: step[key] for key in ("call_id", "tool_version") if key in step},
            "source_message": step["source_message"], "version_before": step["version_before"],
            "version_after": step["version_after"], "hit_count": len(step["hit_ids"]),
            "change_count": len(step["changes"]), "selection_count": len(step["selection_after"]),
            **({"error": step["error"]} if step["status"] == "failed" else {})}


class Session:
    def __init__(self, initial_world):
        validate_world(initial_world)
        self.world = deepcopy(initial_world)
        self.selection = []
        self.branch = "main"
        self.session_id = str(uuid4())
        self.revision = 0
        self._lock = RLock()
        self._receipts = {}
        self._records = {"main": {"record_format": 1, "branch": "main",
                                  "initial_world": deepcopy(initial_world), "steps": []}}
        self._heads = {"main": 0}

    @classmethod
    def from_record(cls, record):
        """Open a format-1 archive at its last recorded step."""
        world, selection = replay(record)
        branch = record.get("branch")
        if not isinstance(branch, str) or not branch:
            raise WorldError("expected a branch name")
        for step in record["steps"]:
            if (not isinstance(step.get("tool"), str) or not isinstance(step.get("args"), dict)
                    or not isinstance(step.get("source_message"), str)):
                raise WorldError(f"invalid tool call metadata at step {step['step']}")
        if not isinstance(record.get("attempts", []), list):
            raise WorldError("attempts must be an array")
        session = cls(record["initial_world"])
        session.branch = branch
        session._records = {branch: deepcopy(record)}
        session._heads = {branch: len(record["steps"])}
        session.world, session.selection = world, selection
        return session

    @property
    def record(self):
        return self._records[self.branch]

    @property
    def head(self):
        return self._heads[self.branch]

    def _next_change(self, *, undo):
        steps = self.record["steps"]
        order = range(self.head - 1, -1, -1) if undo else range(self.head, len(steps))
        return next((steps[i] for i in order if _changed(steps[i])), None)

    def _state(self):
        undo_step = self._next_change(undo=True)
        redo_step = self._next_change(undo=False)
        return {"session_id": self.session_id, "branch": self.branch, "head": self.head, "tip": len(self.record["steps"]),
                "revision": self.revision, "world_version": self.world["version"],
                "selection": self.selection.copy(), "branches": list(self._records),
                "can_undo": undo_step is not None, "undo_step": _summary(undo_step) if undo_step else None,
                "can_redo": redo_step is not None, "redo_step": _summary(redo_step) if redo_step else None}

    def invoke(self, tool, args, source_message="", expected_revision=None, *,
               call_id=None, tool_version=1, branch=None, session_id=None):
        """Serialize tool calls and replay keyed writes for the lifetime of this session."""
        with self._lock:
            response = {"status": "failed", "result": {}}
            receipt_key = None
            try:
                entry = TOOL_REGISTRY.get(tool) if isinstance(tool, str) else None
                if call_id is not None:
                    if not isinstance(call_id, str) or not call_id.strip():
                        raise CallError("invalid_request", "call_id must be a non-empty string")
                    response["call_id"] = call_id
                if session_id is not None:
                    if not isinstance(session_id, str) or not session_id.strip():
                        raise CallError("invalid_request", "session_id must be a non-empty string")
                    if session_id != self.session_id:
                        raise CallError("session_conflict", "session_id must match the current session")
                if call_id is not None:
                    key = _request_key(tool, entry, tool_version, session_id, branch, args, source_message,
                                       expected_revision)
                    if call_id in self._receipts:
                        previous_key, previous_response = self._receipts[call_id]
                        if key == previous_key:
                            return deepcopy(previous_response)
                        raise CallError("call_id_conflict", "call_id was used for a different request")
                    if entry is not None and not entry.read_only:
                        receipt_key = key
                if entry is None:
                    raise CallError("unknown_tool", f"unknown tool: {tool}")
                if type(tool_version) is not int or tool_version != entry.tool_version:
                    raise CallError("unsupported_tool_version", f"unsupported version of {tool}: {tool_version}")
                if not isinstance(args, dict) or not isinstance(source_message, str):
                    raise CallError("invalid_request", "args must be an object and source_message must be a string")
                if branch is not None:
                    if not isinstance(branch, str) or not branch.strip():
                        raise CallError("invalid_request", "branch must be a non-empty string")
                    if entry.read_only:
                        if "branch" in args and branch != args["branch"]:
                            raise CallError("branch_conflict", "branch differs from args.branch")
                        args = {**args, "branch": branch}
                    elif branch != self.branch:
                        raise CallError("branch_conflict", "branch must match the active branch")
                if not entry.read_only and (type(expected_revision) is not int
                                            or expected_revision != self.revision):
                    raise CallError("revision_conflict", "expected_revision must match the current session revision")
                if entry.geometry:
                    step, error_code = self._geometry_call(tool, args, source_message, call_id, tool_version)
                    response["result"] = {"step": step}
                    if error_code:
                        raise CallError(error_code, step["error"])
                else:
                    response["result"] = getattr(self, entry.handler)(**args)
            except (WorldError, TypeError, KeyError) as exc:
                response.update(error=str(exc), error_code=getattr(exc, "code", "invalid_arguments"))
            else:
                response["status"] = "ok"
            response["state"] = self._state()
            if receipt_key is not None:
                self._receipts[call_id] = (receipt_key, deepcopy(response))
            return response

    def call(self, tool, args, source_message):
        """Legacy callers receive raw geometry steps. History tools return the invoke envelope."""
        with self._lock:
            entry = TOOL_REGISTRY.get(tool)
            if entry is None:
                step, _ = self._geometry_call(tool, args, source_message)
                return step
            response = self.invoke(tool, args, source_message, expected_revision=self.revision)
            return response["result"].get("step", response) if entry.geometry else response

    def _geometry_call(self, tool, args, source_message, call_id=None, tool_version=1):
        before = self.world
        step_id = self.head + 1
        step = {"step": step_id, "parent_step": step_id - 1 or None,
                "source_message": source_message, "tool": tool, "args": deepcopy(args),
                "version_before": before["version"], "version_after": before["version"],
                "selection_before": self.selection.copy(), "selection_after": self.selection.copy(),
                "hit_ids": [], "changes": [], "status": "failed"}
        if call_id is not None:
            step.update(call_id=call_id, tool_version=tool_version)
        error_code = None
        try:
            world, selection, hits = self._execute(tool, args)
        except (WorldError, TypeError, KeyError, OverflowError) as exc:
            step["error"] = str(exc)
            error_code = "version_conflict" if isinstance(exc, WorldVersionConflict) else "invalid_arguments"
        else:
            original = {e["id"]: e for e in before["entities"]}
            changes = [{"before": original.get(e["id"]), "after": e} for e in world["entities"]
                       if e != original.get(e["id"])]
            step.update(status="ok", version_after=world["version"], hit_ids=hits.copy(),
                        changes=deepcopy(changes), selection_after=selection.copy())
        if self.head < len(self.record["steps"]):
            if not _changed(step):
                # An attempt from an old step has no place on its recorded future.
                # Retain it beside the timeline for inspection, anchored to its parent.
                if step["status"] == "ok":
                    step["version_after"] = before["version"]
                step["attempt_only"] = True
                self.record.setdefault("attempts", []).append(deepcopy(step))
                self.revision += 1
                return step, error_code
            self._fork()
        if step["status"] == "ok":
            self.world, self.selection = world, selection
        self.record["steps"].append(deepcopy(step))
        self._heads[self.branch] = step_id
        self.revision += 1
        return step, error_code

    def _execute(self, tool, args):
        entry = TOOL_REGISTRY.get(tool)
        if entry is None or not entry.geometry:
            raise WorldError(f"unknown geometry tool: {tool}")
        return entry.handler(self.world, self.selection, **args)

    def _fork(self):
        number = len(self._records)
        while f"branch-{number}" in self._records:
            number += 1
        name = f"branch-{number}"
        record = {"record_format": 1, "branch": name, "initial_world": deepcopy(self.record["initial_world"]),
                  "steps": deepcopy(self.record["steps"][:self.head]),
                  "parent_branch": self.branch, "fork_step": self.head}
        self._records[name] = record
        self._heads[name] = self.head
        self.branch = name

    def _restore(self, branch, head):
        world, selection = replay(self._records[branch], head)
        self.branch, self._heads[branch] = branch, head
        self.world, self.selection = world, selection
        self.revision += 1

    def _undo(self):
        step = self._next_change(undo=True)
        if step is None:
            raise WorldError("nothing to undo")
        self._restore(self.branch, step["step"] - 1)
        return {"step": _summary(step)}

    def _redo(self):
        steps = self.record["steps"]
        step = self._next_change(undo=False)
        if step is None:
            raise WorldError("nothing to redo")
        # Include trailing unchanged entries until the next undoable action.
        head = step["step"]
        while head < len(steps) and not _changed(steps[head]):
            head += 1
        self._restore(self.branch, head)
        return {"step": _summary(step)}

    def _switch(self, branch):
        if branch not in self._records:
            raise WorldError(f"unknown branch: {branch}")
        if self.branch != branch:
            self._restore(branch, self._heads[branch])
        return {"branch": branch}

    def _read(self, branch=None, step=None, limit=20, before_step=None, include_record=False):
        branch = self.branch if branch is None else branch
        if branch not in self._records:
            raise WorldError(f"unknown branch: {branch}")
        record = self._records[branch]
        steps = record["steps"]
        tip = len(steps)
        if type(limit) is not int or not 0 <= limit <= 100:
            raise WorldError("limit must be between 0 and 100")
        if before_step is None:
            before_step = tip + 1
        if type(before_step) is not int or not 1 <= before_step <= tip + 1:
            raise WorldError(f"before_step must be between 1 and {tip + 1}")
        if type(include_record) is not bool:
            raise WorldError("include_record must be a boolean")
        start = max(0, before_step - 1 - limit)
        result = {"branch": branch, "head": self._heads[branch], "tip": tip,
                  "attempt_count": len(record.get("attempts", [])),
                  "steps": [_summary(s) for s in steps[start:before_step - 1]],
                  "next_before_step": start + 1 if start and limit else None}
        if step is not None:
            if type(step) is not int or not 0 <= step <= tip:
                raise WorldError(f"step must be between 0 and {tip}")
            result["step"] = deepcopy(steps[step - 1]) if step else None
        if include_record:
            result["record"] = deepcopy(record)
        return result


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
