"""Execute cube operations, navigate editing history and replay saved results."""

from copy import deepcopy
from contextlib import contextmanager, nullcontext
import json
from threading import RLock
from uuid import uuid4

from .operations import WorldVersionConflict
from .queries import query_cube_clearance
from .scene_distance import query_scene_distance
from . import importers
from .render import DEFAULT_IMAGE_SIZE, MAX_IMAGE_SIZE, MIN_IMAGE_SIZE, VIEW_NAMES, render_views
from .store import BranchStore
from .tools import DEFAULT_VIEWS, TOOL_REGISTRY, tool_definitions
from .world import WorldError, finite_number, validate_world


_OMITTED = object()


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
    def __init__(self, initial_world, *, db_path=None):
        self._open({"record_format": 1, "branch": "main", "initial_world": initial_world, "steps": []}, db_path)

    @classmethod
    def from_record(cls, record, *, db_path=None):
        """Resume the database, or seed it from a format-1 archive or a zero-argument loader."""
        session = cls.__new__(cls)
        session._open(record, db_path)
        return session

    def _open(self, record, db_path):
        self._lock = RLock()
        self.session_id = str(uuid4())
        self._store = BranchStore(db_path)
        try:
            saved = self._store.load_state()
            if saved is None:
                if callable(record):
                    record = record()
                if not isinstance(record, dict) or not isinstance(record.get("steps"), list):
                    raise WorldError("steps must be an array")
                if type(record.get("record_format")) is not int or record["record_format"] != 1:
                    raise WorldError("unsupported record format")
                if not isinstance(record.get("branch"), str) or not record["branch"]:
                    raise WorldError("expected a branch name")
                if not isinstance(record.get("attempts", []), list):
                    raise WorldError("attempts must be an array")
                if "initial_world" not in record:
                    raise WorldError("expected an initial world")
                for step in record["steps"]:
                    if (not isinstance(step, dict) or not isinstance(step.get("tool"), str)
                            or not isinstance(step.get("args"), dict) or not isinstance(step.get("source_message"), str)):
                        raise WorldError("invalid tool call metadata")
                with self._store.atomic():
                    self._store.import_record(record)
                    saved = (record["branch"], 0)
                    self._store.set_state(*saved)
            self.branch, self.revision = saved
            self.world, self.selection = self._store.snapshot(self.branch, self.head)
        except BaseException:
            self._store.close()
            raise

    def close(self):
        with self._lock:
            self._store.close()

    @contextmanager
    def _edit(self):
        before = self.branch, self.revision, self.world, self.selection
        try:
            with self._store.atomic():
                yield
                if self.revision != before[1]:
                    self._store.set_state(self.branch, self.revision)
        except BaseException:
            self.branch, self.revision, self.world, self.selection = before
            raise

    @property
    def record(self):
        """Explicit full format-1 export of the active branch."""
        with self._lock:
            return self._store.export_record(self.branch)

    @property
    def head(self):
        return self._store.head(self.branch)

    def _next_change(self, *, undo):
        return self._store.next_change(self.branch, self.head, undo=undo)

    def _state(self):
        undo_step = self._next_change(undo=True)
        redo_step = self._next_change(undo=False)
        return {"session_id": self.session_id, "branch": self.branch, "head": self.head, "tip": self._store.tip(self.branch),
                "revision": self.revision, "world_version": self.world["version"],
                "selection": self.selection.copy(), "branches": self._store.branches(),
                "region_focus": self._store.region_focus(),
                "can_undo": undo_step is not None, "undo_step": undo_step,
                "can_redo": redo_step is not None, "redo_step": redo_step}

    def invoke(self, tool, args, source_message="", expected_revision=None, *,
               call_id=None, tool_version=1, branch=None, session_id=None):
        """Atomically commit writes and their receipts. Render bound snapshots outside the lock."""
        entry = TOOL_REGISTRY.get(tool) if isinstance(tool, str) else None
        with self._lock, (self._edit() if entry is not None and not entry.read_only else nullcontext()):
            response = {"status": "failed", "result": {}}
            receipt_key = None
            deferred_read = None
            try:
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
                    receipt = self._store.get_receipt(call_id)
                    if receipt is not None:
                        previous_key, previous_response = receipt
                        if key == previous_key:
                            return previous_response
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
                    result = getattr(self, entry.handler)(**args)
                    if entry.read_only and callable(result):
                        deferred_read = result
                    else:
                        response["result"] = result
            except (WorldError, TypeError, KeyError) as exc:
                response.update(error=str(exc), error_code=getattr(exc, "code", "invalid_arguments"))
            else:
                response["status"] = "ok"
            response["state"] = self._state()
            if receipt_key is not None:
                self._store.put_receipt(call_id, receipt_key, response)
        # Expensive reads operate on their captured inputs after releasing the session lock.
        if deferred_read is not None:
            try:
                response["result"] = deferred_read()
            except WorldError as exc:
                response.update(status="failed", error=str(exc),
                                error_code=getattr(exc, "code", "invalid_arguments"))
            except (ValueError, ArithmeticError) as exc:
                response.update(status="failed", error=str(exc), error_code="render_failed")
        return response

    def call(self, tool, args, source_message):
        """Legacy callers receive raw geometry steps. History tools return the invoke envelope."""
        entry = TOOL_REGISTRY.get(tool)
        if entry is not None and entry.read_only:
            return self.invoke(tool, args, source_message)
        with self._lock:
            if entry is None:
                with self._edit():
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
            if world["format_version"] != before["format_version"]:
                step["format_version_after"] = world["format_version"]
        if self.head < self._store.tip(self.branch):
            if not _changed(step):
                # An attempt from an old step has no place on its recorded future.
                # Retain it beside the timeline for inspection, anchored to its parent.
                if step["status"] == "ok":
                    step["version_after"] = before["version"]
                step["attempt_only"] = True
                self._store.add_attempt(self.branch, step)
                self.revision += 1
                return step, error_code
            self._fork()
        if step["status"] == "ok":
            self.world, self.selection = world, selection
        self._store.append(self.branch, step, self.world, self.selection)
        self.revision += 1
        return step, error_code

    def _execute(self, tool, args):
        entry = TOOL_REGISTRY.get(tool)
        if entry is None or not entry.geometry:
            raise WorldError(f"unknown geometry tool: {tool}")
        handler = entry.handler if callable(entry.handler) else getattr(self, entry.handler)
        return handler(self.world, self.selection, **args)

    def _fork(self):
        branches = self._store.branches()
        number = len(branches)
        while f"branch-{number}" in branches:
            number += 1
        name = f"branch-{number}"
        self._store.fork(self.branch, name, self.head)
        self.branch = name

    def _restore(self, branch, head):
        world, selection = self._store.snapshot(branch, head)
        self._store.set_head(branch, head)
        self.branch = branch
        self.world, self.selection = world, selection
        self.revision += 1

    def _undo(self):
        step = self._next_change(undo=True)
        if step is None:
            raise WorldError("nothing to undo")
        self._restore(self.branch, step["step"] - 1)
        return {"step": step}

    def _redo(self):
        step = self._next_change(undo=False)
        if step is None:
            raise WorldError("nothing to redo")
        # Include trailing unchanged entries until the next undoable action.
        following = self._store.next_change(self.branch, step["step"], undo=False)
        head = following["step"] - 1 if following else self._store.tip(self.branch)
        self._restore(self.branch, head)
        return {"step": step}

    def _switch(self, branch):
        if branch not in self._store.branches():
            raise WorldError(f"unknown branch: {branch}")
        if self.branch != branch:
            self._restore(branch, self._store.head(branch))
        return {"branch": branch}

    def _read(self, branch=None, step=None, limit=20, before_step=None, include_record=False):
        branch = self.branch if branch is None else branch
        if branch not in self._store.branches():
            raise WorldError(f"unknown branch: {branch}")
        tip = self._store.tip(branch)
        if type(limit) is not int or not 0 <= limit <= 100:
            raise WorldError("limit must be between 0 and 100")
        if before_step is None:
            before_step = tip + 1
        if type(before_step) is not int or not 1 <= before_step <= tip + 1:
            raise WorldError(f"before_step must be between 1 and {tip + 1}")
        if type(include_record) is not bool:
            raise WorldError("include_record must be a boolean")
        start = max(0, before_step - 1 - limit)
        result = {"branch": branch, "head": self._store.head(branch), "tip": tip,
                  "attempt_count": self._store.attempt_count(branch),
                  "steps": self._store.page(branch, before_step, limit),
                  "next_before_step": start + 1 if start and limit else None}
        if step is not None:
            if type(step) is not int or not 0 <= step <= tip:
                raise WorldError(f"step must be between 0 and {tip}")
            result["step"] = self._store.get_step(branch, step) if step else None
        if include_record:
            result["record"] = self._store.export_record(branch)
        return result

    def _snapshot_position(self, branch, step):
        branch = self.branch if branch is _OMITTED else branch
        if not isinstance(branch, str) or branch not in self._store.branches():
            raise WorldError(f"unknown branch: {branch}")
        step = self._store.head(branch) if step is _OMITTED else step
        tip = self._store.tip(branch)
        if type(step) is not int or not 0 <= step <= tip:
            raise WorldError(f"step must be between 0 and {tip}")
        return branch, step

    def _snapshot(self, branch, step):
        branch, step = self._snapshot_position(branch, step)
        if branch == self.branch and step == self.head:
            world, selection = deepcopy(self.world), self.selection.copy()
        else:
            world, selection = self._store.snapshot(branch, step)
        return branch, step, world, selection

    def _read_state(self, *, branch=_OMITTED, step=_OMITTED):
        branch, step, world, selection = self._snapshot(branch, step)
        entry = self._store.get_step(branch, step) if step else None
        assets = self._world_assets(world)
        return {"branch": branch, "step": step, "world_version": world["version"], "world": world,
                "selection": selection, "entry": entry, **({"geometry_assets": assets} if assets else {})}

    def _world_assets(self, world):
        references = {entity["geometry_ref"] for entity in world["entities"] if entity.get("geometry_ref")}
        return {reference: self._store.get_asset(reference) for reference in sorted(references)}

    def _import_model_asset(self, source_path, voxel_size_m=0.2, part_ids=None):
        manifest, source_bytes = importers.import_model(source_path, voxel_size_m, part_ids)
        self._store.put_geometry_blob(manifest["source_blob_ref"], source_bytes)
        inserted = self._store.put_asset(manifest["asset_ref"], manifest)
        if inserted:
            self.revision += 1
        return {
            "asset_ref": manifest["asset_ref"],
            "kind": manifest["kind"],
            "source": manifest["source"],
            "voxel_size_m": manifest["voxel_size_m"],
            "bounds_m": manifest["bounds_m"],
            "import_report": manifest["import_report"],
            "parts": [{"part_id": part["part_id"], "triangle_count": part["triangle_count"],
                       "closed_mesh": part["closed_mesh"], "occupancy_semantics": part["occupancy_semantics"],
                       "voxel_count": part["octree"]["occupied_cells"],
                       "octree_node_count": len(part["octree"]["nodes"]),
                       "bounds_m": part["bounds_m"]} for part in manifest["parts"]],
        }

    def _instantiate_geometry_asset(self, world, selection, *, base_version, asset_ref, entity_id,
                                    translation_m):
        if type(base_version) is not int or base_version != world["version"]:
            raise WorldVersionConflict("base_version does not match the current version")
        if not isinstance(entity_id, str) or not entity_id.strip():
            raise WorldError("entity_id must be a non-empty string")
        if any(entity["id"] == entity_id for entity in world["entities"]):
            raise WorldError(f"entity ID already exists: {entity_id}")
        if (not isinstance(translation_m, list) or len(translation_m) != 3
                or not all(finite_number(value) for value in translation_m)):
            raise WorldError("translation_m must contain three finite coordinates")
        asset = self._store.get_asset(asset_ref)
        if asset.get("kind") != "voxel_octree" or asset.get("asset_format") != 2:
            raise WorldError("instantiate_geometry_asset requires a v2 voxel_octree asset")
        entity = {
            "id": entity_id,
            "geometry_version": 0,
            "local_cell": [0, 0, 0],
            "translation_m": list(translation_m),
            "geometry_ref": asset_ref,
            "local_bounds_m": asset["voxel_bounds_m"],
        }
        updated = {**world, "format_version": 2, "version": world["version"] + 1,
                   "parent_version": world["version"], "entities": [*deepcopy(world["entities"]), entity]}
        validate_world(updated)
        return updated, [entity_id], [entity_id]

    def _prepare_query_cube_clearance(self, *, entity_id, point_m, query_options=None,
                                      branch=_OMITTED, step=_OMITTED):
        branch, step, world, _ = self._snapshot(branch, step)

        def query():
            result = query_cube_clearance(world, entity_id, point_m, query_options)
            return {"branch": branch, "step": step, **result}

        return query

    def _prepare_query_scene_distance(self, *, point_m, query_options=None,
                                      branch=_OMITTED, step=_OMITTED):
        branch, step, world, _ = self._snapshot(branch, step)
        assets = self._world_assets(world)

        def query():
            result = query_scene_distance(world, point_m, query_options, geometry_assets=assets)
            return {"branch": branch, "step": step, **result}

        return query

    def _generate_chair_asset(self, **args):
        from .generators.chair import generate_chair_asset

        asset = generate_chair_asset(args)
        inserted = self._store.put_asset(asset["asset_ref"], asset)
        if inserted:
            self.revision += 1
        return {"asset_ref": asset["asset_ref"], "generator": asset["generator"],
                "object": deepcopy(asset["object"]), "parameters": deepcopy(asset["parameters"]),
                "voxel_grid": deepcopy(asset["voxel_grid"]),
                "parts": [{"part_id": part["part_id"], "bounds_m": deepcopy(part["geometry"]["bounds_m"]),
                           "voxel_count": part["geometry"]["voxel_count"]} for part in asset["parts"]]}

    def _read_geometry_asset(self, asset_ref, *, part_id=_OMITTED, depth=0, morton=0, branch=_OMITTED):
        if branch is not _OMITTED and branch not in self._store.branches():
            raise WorldError(f"unknown branch: {branch}")
        if part_id is _OMITTED:
            if type(depth) is not int or type(morton) is not int or depth != 0 or morton != 0:
                raise WorldError("a node address requires part_id")
            return self._store.get_asset(asset_ref)
        return self._store.read_octree_node(asset_ref, part_id, depth, morton)

    def _resolve_region(self, entity_id, *, branch=_OMITTED, step=_OMITTED,
                        part_id=_OMITTED, depth=_OMITTED, morton=_OMITTED):
        branch, step, world, _ = self._snapshot(branch, step)
        entity = next((item for item in world["entities"] if item["id"] == entity_id), None)
        if entity is None:
            raise WorldError(f"unknown entity_id in {branch} step {step}: {entity_id}")
        asset_ref = entity.get("geometry_ref")
        node, children, parts = None, [], []
        if part_id is _OMITTED:
            if depth is not _OMITTED or morton is not _OMITTED:
                raise WorldError("a node address requires part_id")
            if asset_ref:
                parts = self._store.region_parts(asset_ref)
                bounds = entity["local_bounds_m"]
            else:
                size = world["cell_size_m"]
                lower = [i * size for i in entity["local_cell"]]
                bounds = {"min": lower, "max": [value + size for value in lower]}
        else:
            if not asset_ref:
                raise WorldError("this cube has no octree parts")
            address = self._store.read_octree_node(asset_ref, part_id, 0 if depth is _OMITTED else depth,
                                                   0 if morton is _OMITTED else morton)
            node, children = address["node"], address["children"]
            parts = self._store.region_parts(asset_ref, part_id)
            lower = node["origin_m"]
            bounds = {"min": lower, "max": [value + node["size_m"] for value in lower]}
        world_bounds = {end: [value + offset for value, offset in zip(corner, entity["translation_m"])]
                        for end, corner in bounds.items()}
        if not all(finite_number(value) for corner in world_bounds.values() for value in corner):
            raise WorldError("region exceeds finite world coordinates")
        return {"kind": "node" if node else "entity", "branch": branch, "step": step,
                "entity_id": entity_id, "world_version": world["version"], "geometry_version": entity["geometry_version"],
                "asset_ref": asset_ref, "part_id": None if part_id is _OMITTED else part_id,
                "depth": node["depth"] if node else None, "morton": node["morton"] if node else None,
                "local_bounds_m": bounds, "world_bounds_m": world_bounds,
                "parts": parts, "node": node, "children": children}

    def _read_region_focus(self, *, branch=_OMITTED, step=_OMITTED):
        position = self._snapshot_position(branch, step)
        focus = self._store.region_focus()
        focus_position = (focus["branch"], focus["step"]) if focus else None
        return {"focus": focus, "is_current": focus_position == (self.branch, self.head),
                "matches_snapshot": focus_position == position}

    def _set_region_focus(self, *, branch, step, clear=False, entity_id=_OMITTED,
                          part_id=_OMITTED, depth=_OMITTED, morton=_OMITTED):
        if type(clear) is not bool:
            raise WorldError("clear must be a boolean")
        if clear:
            self._snapshot_position(branch, step)
            if any(value is not _OMITTED for value in (entity_id, part_id, depth, morton)):
                raise WorldError("clear cannot be combined with a region address")
            target = None
        else:
            if not isinstance(entity_id, str) or not entity_id.strip():
                raise WorldError("set_region_focus requires an entity_id or clear=true")
            target = self._resolve_region(entity_id, branch=branch, step=step, part_id=part_id,
                                          depth=depth, morton=morton)
        if self._store.region_focus() != target:
            self._store.set_region_focus(target)
            self.revision += 1
        return self._read_region_focus(branch=branch, step=step)

    def _prepare_capture(self, *, branch=_OMITTED, step=_OMITTED, views=_OMITTED,
                         width=DEFAULT_IMAGE_SIZE, height=DEFAULT_IMAGE_SIZE):
        """Bind branch, historical world and selection together while holding the session lock."""
        if views is _OMITTED:
            views = list(DEFAULT_VIEWS)
        if (not isinstance(views, list) or not 1 <= len(views) <= len(VIEW_NAMES)
                or any(view not in VIEW_NAMES for view in views) or len(set(views)) != len(views)):
            raise WorldError("views must be a non-empty array of distinct supported view names")
        if any(type(n) is not int or not MIN_IMAGE_SIZE <= n <= MAX_IMAGE_SIZE for n in (width, height)):
            raise WorldError(f"width and height must be integers between {MIN_IMAGE_SIZE} and {MAX_IMAGE_SIZE}")
        views = views.copy()
        branch, step, world, selection = self._snapshot(branch, step)
        geometry_assets = self._world_assets(world)

        def capture():
            if geometry_assets:
                images = render_views(world, selection, views, width, height, geometry_assets=geometry_assets)
            else:
                images = render_views(world, selection, views, width, height)
            return {"branch": branch, "step": step, "world_version": world["version"], "images": images}

        return capture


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
                world, selection = _apply_step(world, selection, saved, index)
            except (WorldError, KeyError, TypeError) as exc:
                raise WorldError(f"step {index}: {exc}") from exc
        return world, selection
    except (KeyError, TypeError) as exc:
        raise WorldError(f"malformed record: {exc}") from exc
