"""Execute cube operations, navigate editing history and replay saved results."""

from copy import deepcopy
from collections import OrderedDict
from contextlib import contextmanager, nullcontext
from functools import lru_cache
from hashlib import sha256
import json
from threading import Lock, RLock
from uuid import uuid4

from .operations import WorldVersionConflict, create_assembly, reparent_entity
from .geometry_components import analyze_connected_components
from .geometry_area import measure_source_surface_area
from .geometry_relations import query_entity_relation
from .geometry_inspection import list_geometry_parts, query_entity_bounds
from .geometry_point import query_point_to_part
from .geometry_sections import measure_triangle_mesh_section
from .projected_distance import query_asset_projected_distance
from .queries import query_cube_clearance
from .scene_distance import query_scene_distance
from . import importers
from .render import DEFAULT_IMAGE_SIZE, MAX_IMAGE_SIZE, MIN_IMAGE_SIZE, VIEW_NAMES, render_views
from .records import replay, step_changed
from .rotation import IDENTITY
from .store import BranchStore
from .tools import DEFAULT_VIEWS, TOOL_REGISTRY, tool_definitions
from .volume import effective_import_report, legacy_report_corrections, part_volume_status
from .world import (DEFAULT_CELL_SIZE_M, WorldError, assembly_members, cube_local_bounds_m, finite_number, geometry_world,
                    placed_bounds, validate_world, world_poses)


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
        return [_normalize_numbers(item, schema.get("items", {})) for item in value]
    if kind == "object" and isinstance(value, dict):
        properties = schema.get("properties", {})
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
        self._surface_area_lock = Lock()
        self._cached_surface_area = lru_cache(maxsize=128)(self._compute_surface_area)
        self._pending_queries = OrderedDict()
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
        with self._surface_area_lock, self._lock:
            self._cached_surface_area.cache_clear()
            self._pending_queries.clear()
            self._store.close()

    @contextmanager
    def locked_store(self):
        """Keep the session snapshot and its store consistent during document I/O."""
        with self._lock:
            yield self._store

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

    def _cursor(self):
        return {"branch": self.branch, "head": self.head, "tip": self._store.tip(self.branch),
                "revision": self.revision, "world_version": self.world["version"]}

    def _state(self):
        undo_step = self._next_change(undo=True)
        redo_step = self._next_change(undo=False)
        return {"session_id": self.session_id, **self._cursor(),
                "selection": self.selection.copy(), "branches": self._store.branches(),
                "region_focus": self._store.region_focus(),
                "can_undo": undo_step is not None, "undo_step": undo_step,
                "can_redo": redo_step is not None, "redo_step": redo_step}

    def invoke(self, tool, args, source_message="", expected_revision=None, *,
               call_id=None, tool_version=1, branch=None, session_id=None, workspace_handler=None, observe=None):
        """Atomically commit writes and their receipts. Render bound snapshots outside the lock."""
        entry = TOOL_REGISTRY.get(tool) if isinstance(tool, str) else None
        session_write = entry is not None and not entry.read_only and entry.scope == "session"
        with self._lock, (self._edit() if session_write else nullcontext()):
            if observe:
                observe("session", before=self._cursor())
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
                            if observe:
                                observe("receipt")
                            return previous_response
                        raise CallError("call_id_conflict", "call_id was used for a different request")
                    if entry is not None and not entry.read_only:
                        receipt_key = key
                if entry is not None and "call_id" in entry.required_envelope and call_id is None:
                    raise CallError("invalid_request", "call_id is required for workspace operations")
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
                        if "branch" in entry.properties:
                            args = {**args, "branch": branch}
                        elif branch not in self._store.branches():
                            # Immutable asset lookups are shared across the project's branches.
                            raise WorldError(f"unknown branch: {branch}")
                    elif branch != self.branch:
                        raise CallError("branch_conflict", "branch must match the active branch")
                if "expected_revision" in entry.required_envelope and (
                        type(expected_revision) is not int or expected_revision != self.revision):
                    raise CallError("revision_conflict", "expected_revision must match the current session revision")
                if entry.scope == "workspace" and workspace_handler is None:
                    raise CallError("workspace_tool_unavailable", "workspace tool requires the document service")
                if observe:
                    handler = entry.handler.__name__ if callable(entry.handler) else entry.handler
                    observe("dispatch", handler=handler or tool)
                if entry.scope == "workspace":
                    response["result"] = workspace_handler(tool, args, call_id, receipt_key)
                elif entry.geometry:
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
                        if tool == "read_geometry_asset" and "import_report" in result:
                            report = effective_import_report(result)
                            if report != result["import_report"]:
                                response["effective_import_report"] = report
            except (WorldError, TypeError, KeyError) as exc:
                response.update(error=str(exc), error_code=getattr(exc, "code", "invalid_arguments"))
            else:
                response["status"] = "ok"
            response["state"] = self._state()
            if receipt_key is not None:
                self._store.put_receipt(call_id, receipt_key, response)
        if session_write and observe:
            observe("committed")
        # Expensive reads operate on their captured inputs after releasing the session lock.
        if deferred_read is not None:
            try:
                if observe:
                    observe("compute")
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
            outcome = self._execute(tool, args)
            world, selection, hits = outcome[:3]
        except (WorldError, TypeError, KeyError, OverflowError) as exc:
            step["error"] = str(exc)
            error_code = "version_conflict" if isinstance(exc, WorldVersionConflict) else "invalid_arguments"
        else:
            original = {e["id"]: e for e in before["entities"]}
            changes = [{"before": original.get(e["id"]), "after": e} for e in world["entities"]
                       if e != original.get(e["id"])]
            step.update(status="ok", version_after=world["version"], hit_ids=hits.copy(),
                        changes=deepcopy(changes), selection_after=selection.copy())
            if len(outcome) == 4:
                step["geometry_edit"] = outcome[3]
            if world["format_version"] != before["format_version"]:
                step["format_version_after"] = world["format_version"]
        if self.head < self._store.tip(self.branch):
            if not step_changed(step):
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

    def _select_top(self, world, selection):
        from .operations import select_top
        hits = select_top(world, self._store.get_asset)
        return world, hits, hits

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
            corrections = legacy_report_corrections(result["record"].get("geometry_assets", {}))
            if corrections:
                result["effective_import_reports"] = corrections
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
        corrections = legacy_report_corrections(assets)
        return {"branch": branch, "step": step, "world_version": world["version"], "world": world,
                "selection": selection, "entry": entry, **({"geometry_assets": assets} if assets else {}),
                **({"effective_import_reports": corrections} if corrections else {})}

    def _world_assets(self, world):
        references = {entity["geometry_ref"] for entity in world["entities"] if entity.get("geometry_ref")}
        return {reference: self._store.get_asset(reference) for reference in sorted(references)}

    def _import_model_asset(self, source_path, voxel_size_m=DEFAULT_CELL_SIZE_M, part_ids=None):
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
        requested_ref = asset_ref
        asset = self._store.get_asset(asset_ref)
        if asset.get("asset_format") == 1 and asset.get("generator", {}).get("name") == "angrid.generators.chair":
            from .native_geometry import chair_to_voxel_asset
            asset = chair_to_voxel_asset(asset)
            asset_ref = asset["asset_ref"]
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
        updated = {**world, "format_version": max(2, world["format_version"]), "version": world["version"] + 1,
                   "parent_version": world["version"], "entities": [*deepcopy(world["entities"]), entity]}
        validate_world(updated)
        if asset_ref != requested_ref:
            self._store.put_asset(asset_ref, asset)
        return updated, [entity_id], [entity_id]

    def _create_assembly(self, world, selection, *, base_version, entity_id, translation_m=None, parent_id=None):
        updated = create_assembly(world, base_version, entity_id, translation_m=translation_m, parent_id=parent_id)
        return updated, [entity_id], [entity_id]

    def _reparent_entity(self, world, selection, *, base_version, entity_id, parent_id=None, keep_world=True):
        updated = reparent_entity(world, base_version, entity_id, parent_id, keep_world=keep_world)
        return updated, selection, [entity_id]

    def _assembly_children(self, *, entity_id=None, branch=_OMITTED, step=_OMITTED):
        branch, step, world, _ = self._snapshot(branch, step)
        return {"branch": branch, "step": step, "world_version": world["version"],
                **assembly_members(world, entity_id)}

    def _generate_plate_asset(self, **args):
        from .native_geometry import generate_plate_asset

        asset = generate_plate_asset(**args)
        if self._store.put_asset(asset["asset_ref"], asset):
            self.revision += 1
        return {"asset_ref": asset["asset_ref"], "recipe": asset["recipe"], "bounds_m": asset["bounds_m"],
                "part_ids": [part["part_id"] for part in asset["parts"]]}

    def _plate_asset(self, world, entity_id):
        target = next((e for e in world["entities"] if e["id"] == entity_id), None)
        if target is None or not target.get("geometry_ref"):
            raise WorldError("entity_id must identify a native plate instance")
        return self._store.get_asset(target["geometry_ref"])

    def _plate_hole_candidate(self, original, world_version, branch, step, entity_id, width_m, depth_m, center_m):
        from .native_geometry import plate_hole_changes, set_plate_hole

        index_work = {"indexed_faces": 0, "reused_face_coverage": 0, "restored_cells": 0}
        candidate = set_plate_hole(original, width_m=width_m, depth_m=depth_m, center_m=center_m,
                                   stats=index_work)
        part = candidate["parts"][0]
        new_hole = part["native_geometry"]["hole_bounds_m"]
        old_hole = original["parts"][0]["native_geometry"].get("hole_bounds_m") or new_hole
        changed_bounds = {"min": list(map(min, old_hole["min"], new_hole["min"])),
                          "max": list(map(max, old_hole["max"], new_hole["max"]))}
        binding = [self.session_id, branch, step, world_version, entity_id,
                   original["asset_ref"], candidate["asset_ref"]]
        preview_ref = sha256(json.dumps(binding, separators=(",", ":")).encode()).hexdigest()
        details = {"entity_id": entity_id, "part_id": part["part_id"], "before_ref": original["asset_ref"],
                   "after_ref": candidate["asset_ref"], "preview_ref": preview_ref, "recipe": candidate["recipe"],
                   "plate_bounds_m": part["bounds_m"], "hole_bounds_m": new_hole,
                   "affected_local_bounds_m": changed_bounds if candidate is not original else None,
                   "surface_index_rebuild": index_work, "dependencies": plate_hole_changes(original, candidate)}
        return candidate, details

    def _preview_plate_hole(self, *, entity_id, width_m, depth_m=None, center_m=None,
                            branch=_OMITTED, step=_OMITTED):
        branch, step, world, _ = self._snapshot(branch, step)
        original = self._plate_asset(world, entity_id)
        version = world["version"]

        def preview():
            _, details = self._plate_hole_candidate(original, version, branch, step, entity_id, width_m, depth_m, center_m)
            return {"branch": branch, "step": step, "world_version": version, **details}

        return preview

    def _edit_plate_hole(self, world, selection, *, base_version, entity_id, width_m,
                         depth_m=None, center_m=None, preview_ref=None):
        if type(base_version) is not int or base_version != world["version"]:
            raise WorldVersionConflict("base_version does not match the current version")
        original = self._plate_asset(world, entity_id)
        candidate, details = self._plate_hole_candidate(original, base_version, self.branch, self.head, entity_id,
                                                        width_m, depth_m, center_m)
        if preview_ref is not None and preview_ref != details["preview_ref"]:
            raise WorldVersionConflict("preview no longer matches the target, snapshot or parameters")
        if details["before_ref"] == details["after_ref"]:
            return world, selection, [entity_id], details
        entities = [({**entity, "geometry_ref": candidate["asset_ref"], "local_bounds_m": candidate["voxel_bounds_m"],
                      "geometry_version": entity["geometry_version"] + 1} if entity["id"] == entity_id else entity)
                    for entity in world["entities"]]
        updated = {**world, "version": world["version"] + 1, "parent_version": world["version"], "entities": entities}
        validate_world(updated)
        self._store.put_asset(candidate["asset_ref"], candidate)
        return updated, selection, [entity_id], details

    def _export_geometry(self, *, branch=_OMITTED, step=_OMITTED, **options):
        from .mesh_export import export_mesh

        branch, step, world, _ = self._snapshot(branch, step)
        assets = {}

        def load_asset(ref):
            with self._lock:
                if ref not in assets:
                    if options.get("surface") == "source":
                        assets[ref] = self._store.indexed_asset(ref, self._lock, part_ids=options.get("part_ids"))
                    else:
                        assets[ref] = self._store.get_asset(ref)
            return assets[ref]

        def source_loader(ref):
            with self._lock:
                return self._store.surface_bytes(assets[ref])

        return lambda: {"branch": branch, "step": step, **export_mesh(world, load_asset, source_loader=source_loader,
                                                                       **options)}

    def _observe_cells(self, *, entity_id, part_id, branch=_OMITTED, step=_OMITTED, **options):
        from .recursive_observation import observe_cells

        branch, step, world, _ = self._snapshot(branch, step)
        entity = next((e for e in world["entities"] if e["id"] == entity_id), None)
        if entity is None or not entity.get("geometry_ref"):
            raise WorldError("entity_id must identify a geometry instance")
        asset = self._store.indexed_asset(entity["geometry_ref"], self._lock, part_ids=[part_id])
        axes, translation = world_poses(world)[entity_id]

        def query():
            result = observe_cells(asset, part_id, **options)
            return {**result, "branch": branch, "step": step, "entity_id": entity_id,
                    "world_version": world["version"], "geometry_version": entity["geometry_version"],
                    "part_bounds_m": asset["parts"][0]["bounds_m"], "translation_m": list(translation),
                    "rotation_axes": list(axes)}

        return query

    def _inspect_cell_surface(self, *, entity_id, part_id, depth, morton, branch=_OMITTED, step=_OMITTED,
                              offset=0, limit=64):
        from .importers.leaf_surface import read_leaf_surface_patches

        branch, step, world, _ = self._snapshot(branch, step)
        entity = next((e for e in world["entities"] if e["id"] == entity_id), None)
        if entity is None or not entity.get("geometry_ref"):
            raise WorldError("entity_id must identify an entity with geometry parts")
        if not isinstance(part_id, str) or not part_id:
            raise WorldError("part_id must be a non-empty string")
        asset = self._store.indexed_asset(entity["geometry_ref"], self._lock,
                                          part_ids=[part_id], include_surface=True)
        source = self._store.surface_bytes(asset)
        axes, shift = world_poses(world)[entity_id]
        return lambda: {"branch": branch, "step": step, "entity_id": entity_id, "geometry_version": entity["geometry_version"],
                        "world_version": world["version"], "translation_m": list(shift),
                        "rotation_axes": list(axes), "asset_ref": asset["asset_ref"],
                        **read_leaf_surface_patches(asset, source, part_id, depth, morton, offset=offset, limit=limit)}

    def _measure_plane_angle(self, *, surface_a, surface_b, branch=_OMITTED, step=_OMITTED):
        from .importers.leaf_surface import leaf_plane_witness, smaller_plane_angle_deg

        branch, step, world, _ = self._snapshot(branch, step)
        poses = world_poses(world)
        inputs = []
        for address in (surface_a, surface_b):
            if not isinstance(address, dict) or set(address) != {"entity_id", "part_id", "depth", "morton", "face_id"}:
                raise WorldError("a surface requires entity_id, part_id, depth, morton and face_id")
            if type(address["face_id"]) is not int or address["face_id"] < 0:
                raise WorldError("face_id must be a non-negative integer")
            entity = next((e for e in world["entities"] if e["id"] == address["entity_id"]), None)
            if not entity or not entity.get("geometry_ref") or not isinstance(address["part_id"], str):
                raise WorldError("a surface must identify a geometry instance and part")
            asset = self._store.indexed_asset(entity["geometry_ref"], self._lock,
                                              part_ids=[address["part_id"]], include_surface=True)
            inputs.append((asset, self._store.surface_bytes(asset), address, *poses[entity["id"]]))

        def query():
            a, b = [leaf_plane_witness(*args) for args in inputs]
            return {"branch": branch, "step": step, "world_version": world["version"],
                    "angle_deg": smaller_plane_angle_deg(a["normal_world"], b["normal_world"]),
                    "geometry_basis": "two_positive_area_clipped_leaf_patches",
                    "surface_a": a, "surface_b": b}
        return query

    def _editable_part_asset(self, world, entity_id):
        entity = next((item for item in world["entities"] if item["id"] == entity_id), None)
        if entity is None or not entity.get("geometry_ref"):
            raise WorldError("entity_id must identify an entity with geometry parts")
        return entity, self._store.get_asset(entity["geometry_ref"])

    def _refine_region(self, world, selection, *, base_version, entity_id, part_id, region_m,
                       target_cell_size_m, max_child_tests=128, max_triangle_tests=100000):
        from .importers.refinement import refine_region

        if type(base_version) is not int or base_version != world["version"]:
            raise WorldVersionConflict("base_version does not match the current version")
        entity, asset = self._editable_part_asset(world, entity_id)
        updated_asset, report = refine_region(asset, self._store.surface_bytes(asset), part_id, region_m,
                                              target_cell_size_m=target_cell_size_m, max_child_tests=max_child_tests,
                                              max_triangle_tests=max_triangle_tests)
        if updated_asset["asset_ref"] == asset["asset_ref"]:
            return world, selection, [entity_id], report
        revised = {**entity, "geometry_version": entity["geometry_version"] + 1,
                   "geometry_ref": updated_asset["asset_ref"], "local_bounds_m": updated_asset["voxel_bounds_m"]}
        updated = {**world, "version": base_version + 1, "parent_version": base_version,
                   "entities": [revised if e["id"] == entity_id else e for e in world["entities"]]}
        validate_world(updated)
        self._store.put_asset(updated_asset["asset_ref"], updated_asset)
        return updated, selection, [entity_id], report

    def _inspect_planar_patch(self, *, entity_id, part_id, seed_face_id, branch=_OMITTED, step=_OMITTED, **options):
        from .planar_patch import inspect_planar_patch

        _, entity, context = self._measurement_target(entity_id, branch, step)
        if not entity.get("geometry_ref"):
            raise WorldError("planar patch inspection requires an instance with source geometry")
        asset = self._store.indexed_asset(entity["geometry_ref"], self._lock, part_ids=[part_id], include_surface=True)
        source = self._store.surface_bytes(asset)
        return lambda: {**context, "rotation_axes": entity.get("rotation_axes", [1, 2, 3]),
                        **inspect_planar_patch(asset, source, part_id, seed_face_id, **options)}

    def _offset_planar_patch(self, world, selection, *, base_version, entity_id, part_id, asset_ref,
                             seed_face_id, offset_m, **options):
        from .planar_patch import offset_planar_patch

        if type(base_version) is not int or base_version != world["version"]:
            raise WorldVersionConflict("base_version does not match the current version")
        entity, asset = self._editable_part_asset(world, entity_id)
        if asset_ref != asset["asset_ref"]:
            raise WorldError("asset_ref must match the source asset used to select seed_face_id")
        after, blob, receipt = offset_planar_patch(asset, self._store.surface_bytes(asset), part_id,
                                                   seed_face_id, offset_m, **options)
        revised = {**entity, "geometry_ref": after["asset_ref"], "local_bounds_m": after["voxel_bounds_m"],
                   "geometry_version": entity["geometry_version"] + 1}
        updated = {**world, "version": base_version + 1, "parent_version": base_version,
                   "entities": [revised if e["id"] == entity_id else e for e in world["entities"]]}
        validate_world(updated)
        self._store.put_geometry_blob(after["source_blob_ref"], blob)
        self._store.put_asset(after["asset_ref"], after)
        return updated, selection, [entity_id], {**receipt, "entity_id": entity_id}

    def _edit_parametric_parts(self, world, selection, *, base_version, entity_id, binding=None,
                               width_m=None, profile_mode=None):
        from .parametric_parts import build_parametric_parts

        if type(base_version) is not int or base_version != world["version"]:
            raise WorldVersionConflict("base_version does not match the current version")
        entity, current = self._editable_part_asset(world, entity_id)
        record = current.get("parametric_parts")
        if binding is not None:
            base = current
            default_width = binding.get("reference_width_m") if isinstance(binding, dict) else None
            default_mode = "source"
        elif record:
            base = self._store.get_asset(record["base_asset_ref"])
            if (record["output_source_sha256"] != current["source"].get("sha256") or
                    {p["part_id"] for p in base["parts"]} != {p["part_id"] for p in current["parts"]}):
                raise WorldError("source parts have changed; bind against the current geometry")
            binding, default_width, default_mode = record["binding"], record["width_m"], record["profile_mode"]
        else:
            raise WorldError("the first parametric edit requires a binding")
        width_m = default_width if width_m is None else width_m
        profile_mode = default_mode if profile_mode is None else profile_mode
        after, blob, receipt = build_parametric_parts(base, self._store.surface_bytes(base),
                                                      binding, width_m, profile_mode)
        revised = {**entity, "geometry_ref": after["asset_ref"], "local_bounds_m": after["voxel_bounds_m"],
                   "geometry_version": entity["geometry_version"] + 1}
        updated = {**world, "version": base_version + 1, "parent_version": base_version,
                   "entities": [revised if e["id"] == entity_id else e for e in world["entities"]]}
        validate_world(updated)
        self._store.put_geometry_blob(after["source_blob_ref"], blob)
        self._store.put_asset(after["asset_ref"], after)
        return updated, selection, [entity_id], {**receipt, "before_ref": current["asset_ref"], "entity_id": entity_id}

    def _extract_part(self, world, selection, *, base_version, entity_id, part_id, new_entity_id):
        return self._change_parts(world, base_version, entity_id, part_id, new_entity_id, None)

    def _split_part(self, world, selection, *, base_version, entity_id, part_id, positive_entity_id=None,
                    plane_point_m, plane_normal, keep_side="both"):
        if keep_side not in ("both", "positive", "negative"):
            raise WorldError("keep_side must be both, positive, or negative")
        if keep_side != "both" and positive_entity_id is not None:
            raise WorldError("positive_entity_id is only used when keeping both sides")
        return self._change_parts(world, base_version, entity_id, part_id, positive_entity_id,
                                  (plane_point_m, plane_normal), keep_side)

    def _inspect_surface_region(self, *, asset_ref, part_id, face_ids):
        from .source_mesh import load_source_part_mesh
        from .surface_region_boundary import inspect_surface_region_boundary

        asset = self._store.indexed_asset(asset_ref, self._lock, part_ids=[part_id], include_surface=True)
        part = next((p for p in asset["parts"] if p["part_id"] == part_id), None)
        if part is None:
            raise WorldError(f"unknown geometry part_id: {part_id}")
        source = self._store.surface_bytes(asset)

        def query():
            mesh = load_source_part_mesh(source, asset, part)
            return {"asset_ref": asset_ref, "part_id": part_id, "coordinate_space": "asset_local",
                    **inspect_surface_region_boundary(mesh, face_ids)}

        return query

    def _detach_surface_region(self, world, selection, *, base_version, entity_id, part_id,
                               asset_ref, new_entity_id, face_ids, interface_triangles=None):
        from .region_detachment import detach_region

        if type(base_version) is not int or base_version != world["version"]:
            raise WorldVersionConflict("base_version does not match the current version")
        entity, asset = self._editable_part_asset(world, entity_id)
        if asset["asset_ref"] != asset_ref:
            raise WorldError("asset_ref must match the source asset used to select the region")
        self._check_new_entity_id(world, new_entity_id)
        pieces = detach_region(asset, self._store.surface_bytes(asset), part_id, face_ids,
                               interface_triangles=interface_triangles)
        return self._store_part_edit(world, entity, asset, part_id, new_entity_id, pieces)

    @staticmethod
    def _check_new_entity_id(world, new_id):
        if not isinstance(new_id, str) or not new_id.strip() or any(e["id"] == new_id for e in world["entities"]):
            raise WorldError("the new entity requires an unused, non-empty ID")

    def _change_parts(self, world, base_version, entity_id, part_id, new_id, plane, keep_side="both"):
        from .part_editing import edit_part

        if type(base_version) is not int or base_version != world["version"]:
            raise WorldVersionConflict("base_version does not match the current version")
        if keep_side == "both":
            self._check_new_entity_id(world, new_id)
        entity, asset = self._editable_part_asset(world, entity_id)
        pieces = edit_part(asset, self._store.surface_bytes(asset), part_id, plane, keep_side)
        return self._store_part_edit(world, entity, asset, part_id, new_id, pieces)

    def _store_part_edit(self, world, entity, asset, part_id, new_id, pieces):
        retained, separated, untouched, details = pieces
        entity_id, base_version = entity["id"], world["version"]
        additions = []
        if separated:
            new = {**entity, "id": new_id, "geometry_version": 0, "geometry_ref": separated[0]["asset_ref"],
                   "local_bounds_m": separated[0]["voxel_bounds_m"]}
            additions.append(new)
            details.update(separated_ref=new["geometry_ref"], new_entity_id=new_id)
        original = {**entity, "geometry_version": entity["geometry_version"] + 1}
        version = world["format_version"]
        if retained:
            original.update(geometry_ref=retained[0]["asset_ref"], local_bounds_m=retained[0]["voxel_bounds_m"])
        else:
            original.pop("geometry_ref")
            original.pop("local_bounds_m")
            original["kind"] = "assembly"
            new.update(parent_id=entity_id, translation_m=[0, 0, 0])
            new.pop("rotation_axes", None)  # the former instance is now the child's oriented parent
            version = max(3, version)
        if untouched:
            used = {e["id"] for e in world["entities"]} | {new_id}
            remainder_id = f"{entity_id}-remaining"
            suffix = 2
            while remainder_id in used:
                remainder_id = f"{entity_id}-remaining-{suffix}"
                suffix += 1
            additions.append({**entity, "id": remainder_id, "geometry_version": 0,
                              "geometry_ref": untouched[0]["asset_ref"], "local_bounds_m": untouched[0]["voxel_bounds_m"]})
            details.update(remaining_entity_id=remainder_id, remaining_ref=untouched[0]["asset_ref"])
        entities = [original if e["id"] == entity_id else e for e in world["entities"]]
        updated = {**world, "format_version": version, "version": base_version + 1,
                   "parent_version": base_version, "entities": [*entities, *additions]}
        validate_world(updated)
        for built in (retained, separated, untouched):
            if built is not None:
                manifest, blob, errors = built
                if blob is not None:
                    self._store.put_geometry_blob(manifest["source_blob_ref"], blob)
                self._store.put_asset(manifest["asset_ref"], manifest)
        details.update(before_ref=asset["asset_ref"], retained_ref=original.get("geometry_ref"),
                       entity_id=entity_id, part_id=part_id, coordinate_space="asset_local")
        return updated, [new_id if separated else entity_id], [entity_id, *(item["id"] for item in additions)], details

    def _prepare_query_cube_clearance(self, *, entity_id, point_m, query_options=None,
                                      branch=_OMITTED, step=_OMITTED):
        branch, step, world, _ = self._snapshot(branch, step)

        def query():
            result = query_cube_clearance(world, entity_id, point_m, query_options)
            return {"branch": branch, "step": step, **result}

        return query

    def _prepare_motion_check_rotation(self, *, moving, obstacles, pivot_m, axis, angle_range_deg,
                                       reference_angle_deg=0, feature_budget=512, cell_pair_budget=4096,
                                       min_interval_deg=0.25, branch=_OMITTED, step=_OMITTED):
        from .rotation_sweep import check_rotation, part_selection

        movers = part_selection(moving, "moving")
        fixed = part_selection(obstacles, "obstacles")
        if set(movers).intersection(fixed):
            raise WorldError("a part cannot be both moving and static")
        branch, step, world, _ = self._snapshot(branch, step)
        entities = {e["id"]: e for e in geometry_world(world)["entities"]}
        assets, sources, entries = {}, {}, {}
        for key in movers + fixed:
            entity_id, part_id = key
            entity = entities.get(entity_id)
            ref = entity.get("geometry_ref") if entity else None
            if not ref:
                raise WorldError(f"expected an imported or native geometry entity: {entity_id}")
            if ref not in assets:
                assets[ref] = self._store.indexed_asset(ref, self._lock, include_surface=True)
                sources[ref] = self._store.surface_bytes(assets[ref])
            asset = assets[ref]
            part = next((p for p in asset["parts"] if p["part_id"] == part_id), None)
            if part is None:
                raise WorldError(f"unknown geometry part: {part_id}")
            entries[key] = entity, asset, part, sources[ref]

        def query():
            result = check_rotation([entries[key] for key in movers], [entries[key] for key in fixed],
                                    pivot_m=pivot_m, axis=axis, angle_range_deg=angle_range_deg,
                                    reference_angle_deg=reference_angle_deg, feature_budget=feature_budget,
                                    cell_pair_budget=cell_pair_budget, min_interval_deg=min_interval_deg)
            return {"branch": branch, "step": step, "world_version": world["version"], **result}

        return query

    def _prepare_query_scene_distance(self, *, point_m, query_options=None,
                                      branch=_OMITTED, step=_OMITTED):
        branch, step, world, _ = self._snapshot(branch, step)
        assets = self._world_assets(world)

        def query():
            result = query_scene_distance(world, point_m, query_options, geometry_assets=assets)
            return {"branch": branch, "step": step, **result}

        return query

    def _prepare_query_entity_relation(self, *, entity_a_id, entity_b_id, part_a_id=None,
                                       part_b_id=None, query_options=None,
                                       branch=_OMITTED, step=_OMITTED):
        branch, step, world, _ = self._snapshot(branch, step)
        targets = ((entity_a_id, part_a_id), (entity_b_id, part_b_id))
        requested_parts = {}
        for entity in world["entities"]:
            ref = entity.get("geometry_ref")
            for target, part_id in targets:
                if ref and entity["id"] == target:
                    if part_id is not None and (not isinstance(part_id, str) or not part_id):
                        raise WorldError("part_id must be a non-empty string")
                    requested_parts.setdefault(ref, set()).add(part_id)
        policy = query_options.get("source_policy") if isinstance(query_options, dict) else None
        assets = {ref: self._store.indexed_asset(ref, self._lock, part_ids=None if None in names else names,
                                                 include_surface=policy in ("source_surface", "source_topology"))
                  for ref, names in requested_parts.items()}

        def source_loader(asset_ref):
            with self._lock:
                return self._store.surface_bytes(assets[asset_ref])

        def query(suspend):
            if policy in ("source_topology", "source_surface"):
                from .surface_clearance import query_surface_clearance
                if policy == "source_topology":
                    from .surface_topology import query_surface_topology
                    query_source = query_surface_topology
                else:
                    query_source = query_surface_clearance
                return query_source(
                    world, entity_a_id, entity_b_id, part_a_id=part_a_id, part_b_id=part_b_id,
                    query_options=query_options, geometry_assets=assets, source_loader=source_loader,
                    _suspend=suspend,
                )
            return query_entity_relation(
                world, entity_a_id, entity_b_id, part_a_id=part_a_id, part_b_id=part_b_id,
                query_options=query_options, geometry_assets=assets, _suspend=suspend,
            )

        return self._adaptive_query({"branch": branch, "step": step}, query)

    def _measurement_target(self, entity_id, branch, step):
        branch, step, world, _ = self._snapshot(branch, step)
        resolved = geometry_world(world)
        entity = next((item for item in resolved["entities"] if item["id"] == entity_id), None)
        if entity is None:
            raise WorldError(f"expected a geometry entity in {branch} step {step}: {entity_id}")
        context = {"branch": branch, "step": step, "world_version": world["version"],
                   "entity_id": entity_id, "translation_m": list(entity["translation_m"])}
        return world, entity, context

    def _prepare_geometry_measure_projection(self, *, entity_id, part_ids=None, component_ids=None, face_ids=None,
                                             plane_point_m=(0, 0, 0),
                                             plane_normal=(0, 0, 1), clip_polygon_uv_m=None,
                                             branch=_OMITTED, step=_OMITTED):
        from .geometry_footprint import measure_projection

        _, entity, context = self._measurement_target(entity_id, branch, step)
        if not entity.get("geometry_ref"):
            raise WorldError("geometry-measure-projection requires an imported or native asset")
        asset = self._store.indexed_asset(entity["geometry_ref"], self._lock, include_surface=True)

        def query():
            with self._lock:
                source = self._store.surface_bytes(asset)
            measurement = measure_projection(asset, source, part_ids=part_ids, plane_point_m=plane_point_m,
                                             component_ids=component_ids, face_ids=face_ids,
                                             plane_normal=plane_normal, clip_polygon_uv_m=clip_polygon_uv_m,
                                             translation_m=entity["translation_m"],
                                             rotation_axes=entity.get("rotation_axes", (1, 2, 3)))
            return {**context, **measurement}

        return query

    def _derive_equal_area_profile(self, **args):
        from .planar_profile import derive_equal_area_profile
        return derive_equal_area_profile(**args)

    def _prepare_geometry_query_projection_containment(
            self, *, entity_id, container_entity_id, part_ids=None, container_part_ids=None,
            plane_point_m=(0, 0, 0), plane_normal=(0, 0, 1), branch=_OMITTED, step=_OMITTED):
        from .geometry_footprint import project_surface, projection_containment

        _, entity, context = self._measurement_target(entity_id, branch, step)
        _, container, _ = self._measurement_target(container_entity_id, context["branch"], context["step"])
        inputs = []
        for item, selection in ((entity, part_ids), (container, container_part_ids)):
            if not item.get("geometry_ref"):
                raise WorldError("projection containment requires imported or native assets")
            asset = self._store.indexed_asset(item["geometry_ref"], self._lock, include_surface=True)
            inputs.append((asset, item, selection))

        def query():
            projected = []
            sources = {}
            for asset, item, selection in inputs:
                ref = asset["asset_ref"]
                if ref not in sources:
                    with self._lock:
                        sources[ref] = self._store.surface_bytes(asset)
                # Only container faces whose projections may meet the subject
                # can change containment. Preserve the full subject, including lines.
                window = projected[0][0].bounds if projected and not projected[0][0].is_empty else None
                shape, _, evidence = project_surface(
                    asset, sources[ref], part_ids=selection, plane_point_m=plane_point_m,
                    plane_normal=plane_normal, translation_m=item["translation_m"],
                    rotation_axes=item.get("rotation_axes", (1, 2, 3)), candidate_bounds_uv_m=window)
                projected.append((shape, evidence))
            (subject_shape, subject), (container_shape, support) = projected
            return {**context, "container_entity_id": container_entity_id, "subject": subject,
                    "container": support, **projection_containment(subject_shape, container_shape)}

        return query

    def _prepare_geometry_measure_volume(self, *, entity_id, part_id=None, method="source_mesh",
                                         branch=_OMITTED, step=_OMITTED):
        from .geometry_volume import measure_asset_volume, measure_cube_volume

        world, entity, context = self._measurement_target(entity_id, branch, step)
        if method not in ("source_mesh", "octree_bounds"):
            raise WorldError("method must be source_mesh or octree_bounds")
        if not entity.get("geometry_ref"):
            if part_id is not None:
                raise WorldError("a lattice cube has no part_id")
            return {**context, **measure_cube_volume(world["cell_size_m"], method=method)}
        if part_id is not None and (not isinstance(part_id, str) or not part_id):
            raise WorldError("part_id must be a non-empty string")
        if method == "source_mesh":
            asset = self._store.indexed_asset(entity["geometry_ref"], self._lock,
                                              part_ids=None if part_id is None else [part_id])
        else:
            asset = self._store.get_asset(entity["geometry_ref"])

        def query():
            source = None
            if method == "source_mesh" and asset.get("source_blob_ref"):
                with self._lock:
                    source = self._store.surface_bytes(asset)
            return {**context, **measure_asset_volume(asset, source, part_id=part_id, method=method)}

        return query

    def _prepare_geometry_measure_projection_distance(
            self, *, entity_id, gate_segment_m, threshold_m, part_id=None,
            part_ids=None, triangle_budget=100_000, projection_target="region", branch=_OMITTED, step=_OMITTED):
        branch, step, world, _ = self._snapshot(branch, step)
        world = geometry_world(world)
        entity = next((item for item in world["entities"] if item["id"] == entity_id), None)
        if entity is None:
            raise WorldError(f"unknown entity_id in {branch} step {step}: {entity_id}")
        asset_ref = entity.get("geometry_ref")
        if not asset_ref:
            raise WorldError("geometry-measure-projection-distance requires imported source geometry or a native asset")
        if part_ids is not None:
            if (part_id is not None or not isinstance(part_ids, list) or not part_ids
                    or not all(isinstance(name, str) and name.strip() for name in part_ids)
                    or len(set(part_ids)) != len(part_ids)):
                raise WorldError("part_ids must be a nonempty list of distinct IDs used without part_id")
        selected = part_ids if part_ids is not None else [part_id] if part_id is not None else None
        asset = self._store.indexed_asset(asset_ref, self._lock, part_ids=selected, include_surface=True)
        translation = list(entity["translation_m"])
        rotation_axes = entity.get("rotation_axes", (1, 2, 3))
        world_version = world["version"]

        def query():
            with self._lock:
                source_bytes = self._store.surface_bytes(asset)
            result = query_asset_projected_distance(
                asset, source_bytes, part_ids if part_ids is not None else part_id, gate_segment_m, threshold_m,
                translation_m=translation, triangle_budget=triangle_budget, rotation_axes=rotation_axes,
                projection_target=projection_target,
            )
            return {"branch": branch, "step": step, "world_version": world_version,
                    "entity_id": entity_id, **result}

        return query

    def _prepare_geometry_measure_section(
            self, *, entity_id, part_id, plane_point_m, plane_normal,
            coordinate_space="world", tolerance_m=1e-9, triangle_budget=100_000,
            branch=_OMITTED, step=_OMITTED):
        measure, _ = self._section_evaluator(entity_id, part_id, plane_normal, coordinate_space,
                                             tolerance_m, triangle_budget, branch, step)
        return lambda: measure(plane_point_m)

    def _prepare_geometry_find_section(self, *, entity_id, part_id, plane_point_m, plane_normal,
                                       target_area_m2, offset_range_m, area_tolerance_m2=1e-6,
                                       max_iterations=32, coordinate_space="world", tolerance_m=1e-9,
                                       triangle_budget=100_000, branch=_OMITTED, step=_OMITTED):
        from .section_search import find_section

        measure, context = self._section_evaluator(entity_id, part_id, plane_normal, coordinate_space,
                                                  tolerance_m, triangle_budget, branch, step)
        return lambda: {**context, **find_section(measure, plane_point_m, plane_normal, offset_range_m,
                                                  target_area_m2, area_tolerance_m2, max_iterations)}

    def _section_evaluator(self, entity_id, part_id, plane_normal, coordinate_space,
                           tolerance_m, triangle_budget, branch, step):
        from functools import cache

        if coordinate_space not in ("asset_local", "world"):
            raise WorldError("coordinate_space must be asset_local or world")
        branch, step, world, _ = self._snapshot(branch, step)
        world = geometry_world(world)
        entity = next((item for item in world["entities"] if item["id"] == entity_id), None)
        if entity is None:
            raise WorldError(f"unknown entity_id in {branch} step {step}: {entity_id}")
        asset_ref = entity.get("geometry_ref")
        if not asset_ref:
            raise WorldError("geometry-measure-section requires imported source geometry or a native asset")
        asset = self._store.indexed_asset(asset_ref, self._lock, part_ids=[part_id], include_surface=True)
        native = asset.get("source", {}).get("format") == "angrid_native"
        if not native and not asset.get("source_blob_ref"):
            raise WorldError("geometry-measure-section requires a hash-verified source mesh")
        part = next((item for item in asset["parts"] if item["part_id"] == part_id), None)
        if part is None:
            raise WorldError(f"unknown part_id: {part_id}")
        translation = list(entity["translation_m"])
        world_version = world["version"]
        source_triangle_count = part["triangle_count"]
        closed_mesh = part.get("closed_mesh")
        volume_classifiable = part_volume_status(part) == "solid_for_closed_meshes"
        completeness_basis = "native_analytic_boundary_all_faces" if native else "hash_verified_source_mesh_all_faces"

        context = {"branch": branch, "step": step, "world_version": world_version, "entity_id": entity_id,
                   "part_id": part_id, "asset_ref": asset_ref, "coordinate_space": coordinate_space}

        @cache
        def source_mesh():
            from .source_mesh import load_source_part_mesh

            with self._lock:
                source_bytes = self._store.surface_bytes(asset)
            return load_source_part_mesh(source_bytes, asset, part)

        def measure(plane_point_m):
            from .plane_candidates import plane_face_candidates

            shift = translation if coordinate_space == "world" else (0, 0, 0)
            axes = entity.get("rotation_axes", IDENTITY) if coordinate_space == "world" else IDENTITY
            face_ids, stats = plane_face_candidates(asset, part, plane_point_m, plane_normal,
                                                   tolerance_m=tolerance_m, translation_m=shift,
                                                   rotation_axes=axes)
            mesh = source_mesh()
            indexed = face_ids is not None
            if not indexed:
                face_ids = list(range(source_triangle_count))
            triangles = mesh.vertices[mesh.faces[face_ids]].tolist()
            result = measure_triangle_mesh_section(
                triangles, face_ids, plane_point_m, plane_normal,
                source_complete=len(face_ids) == source_triangle_count, section_candidates_complete=indexed,
                closed_mesh=closed_mesh, volume_classifiable=volume_classifiable,
                coordinate_space=coordinate_space, tolerance_m=tolerance_m,
                translation_m=shift, rotation_axes=axes, triangle_budget=triangle_budget,
                mesh_origin=mesh.vertices[mesh.faces[0, 0]].tolist(),
            )
            return {
                **context,
                "translation_m": translation,
                "source_triangle_count": source_triangle_count,
                **({"rotation_axes": entity["rotation_axes"]} if "rotation_axes" in entity else {}),
                "source_completeness_basis": completeness_basis,
                "section_coverage_basis": "conservative_octree_plane_slab" if indexed else "all_source_faces",
                **stats,
                **result,
            }

        return measure, context

    def _prepare_geometry_measure_surface_area(self, *, entity_id, part_id,
                                               branch=_OMITTED, step=_OMITTED):
        _, entity, context = self._measurement_target(entity_id, branch, step)
        asset_ref = entity.get("geometry_ref")
        if not asset_ref:
            raise WorldError("geometry-measure-surface-area requires imported source geometry or a native asset")
        if not isinstance(part_id, str) or not part_id:
            raise WorldError("part_id must be a non-empty string")

        def query():
            # Coalesce concurrent misses while leaving edits and other queries free to run.
            with self._surface_area_lock:
                result = self._cached_surface_area(asset_ref, part_id)
            return {**context, **result}

        return query

    def _compute_surface_area(self, asset_ref, part_id):
        with self._lock:
            asset = self._store.indexed_asset(asset_ref, self._lock, part_ids=[part_id])
            if not asset["parts"]:
                raise WorldError(f"unknown part_id: {part_id}")
            if not asset.get("source_blob_ref") and asset.get("source", {}).get("format") != "angrid_native":
                raise WorldError("geometry-measure-surface-area requires a hash-verified source mesh")
            source_bytes = self._store.surface_bytes(asset)
        return measure_source_surface_area(asset, asset["parts"][0], source_bytes)

    def _adaptive_query(self, context, start):
        """Bind a resumable frontier to its captured world, separately from editing history."""
        pending = []

        def run(operation):
            pending.clear()
            result = {**context, **operation()}
            if pending:
                token = uuid4().hex
                with self._lock:
                    self._pending_queries[token] = (context, run, pending.pop())
                    if len(self._pending_queries) > 8:
                        self._pending_queries.popitem(last=False)
                result["continuation_ref"] = token
            return result

        return lambda: run(lambda: start(pending.append))

    def _resume_geometry_query(self, continuation_ref, max_cells, triangle_budget=None, branch=_OMITTED):
        if not isinstance(continuation_ref, str) or continuation_ref not in self._pending_queries:
            raise WorldError("unknown or expired continuation_ref")
        for name, value in (("max_cells", max_cells), ("triangle_budget", triangle_budget)):
            if name == "triangle_budget" and value is None:
                continue
            if type(value) is not int or not 1 <= value <= 1_000_000:
                raise WorldError(f"{name} must be an integer between 1 and 1000000")
        context, run, resume = self._pending_queries[continuation_ref]
        if branch is not _OMITTED and branch != context["branch"]:
            raise WorldError("continuation_ref belongs to a different branch")
        del self._pending_queries[continuation_ref]
        return lambda: run(lambda: resume(max_cells, triangle_budget=triangle_budget))

    def _list_geometry_parts(self, asset_ref, offset=0, limit=100):
        return list_geometry_parts(self._store.get_asset(asset_ref), offset=offset, limit=limit)

    def _list_findings(self):
        rows = self._store.db.execute("SELECT body FROM project_findings ORDER BY rowid DESC")
        return {"findings": [json.loads(row[0]) for row in rows]}

    def _save_finding(self, *, id, title, summary, details=None, evidence_call_ids=None):
        for name, value, limit in (("id", id, 128), ("title", title, 200), ("summary", summary, 4000)):
            if not isinstance(value, str) or not value.strip() or len(value) > limit:
                raise WorldError(f"{name} must contain 1 to {limit} characters")
        if details is not None and not isinstance(details, dict):
            raise WorldError("details must be an object")
        evidence = [] if evidence_call_ids is None else evidence_call_ids
        if (not isinstance(evidence, list) or len(evidence) > 256
                or any(not isinstance(x, str) or not x.isascii() or not x.isdecimal() or len(x) > 19
                       for x in evidence) or len(set(evidence)) != len(evidence)):
            raise WorldError("evidence_call_ids must be distinct execution IDs")
        finding = {"id": id, "title": title, "summary": summary, "details": details or {},
                   "evidence_call_ids": evidence, "branch": self.branch, "step": self.head,
                   "world_version": self.world["version"]}
        body = json.dumps(finding, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        if len(body.encode("utf-8")) > 512 * 1024:
            raise WorldError("finding exceeds 512 KiB")
        self._store.db.execute("INSERT OR REPLACE INTO project_findings(branch,step,id,body) VALUES(?,?,?,?)",
                               (self.branch, self.head, id, body))
        self.revision += 1
        return finding

    def _prepare_geometry_survey_levels(self, *, entity_id, part_id, axis="z", range_m=None,
                                       max_cells=100_000, triangle_budget=100_000,
                                       branch=_OMITTED, step=_OMITTED):
        from .surface_levels import survey_surface_levels

        _, entity, context = self._measurement_target(entity_id, branch, step)
        if not entity.get("geometry_ref"):
            raise WorldError("surface levels require a geometry asset")
        asset = self._store.indexed_asset(entity["geometry_ref"], self._lock, part_ids=[part_id], include_surface=True)

        def query():
            with self._lock:
                source = self._store.surface_bytes(asset)
            return {**context, **survey_surface_levels(asset, source, part_id, axis=axis, range_m=range_m,
                                                       max_cells=max_cells, triangle_budget=triangle_budget)}

        return query

    def _prepare_geometry_analyze_recesses(self, *, asset_ref, part_id, top_z_m=None, triangle_budget=100_000):
        from .surface_recesses import analyze_surface_recesses

        asset = self._store.get_asset(asset_ref)
        source = self._store.surface_bytes(asset)
        return lambda: analyze_surface_recesses(asset, source, part_id, top_z_m=top_z_m,
                                                triangle_budget=triangle_budget)

    def _prepare_match_planar_landmarks(self, *, source_xy_m, target_xy_m, rms_tolerance_m, permutation_budget=720):
        from .planar_registration import match_planar_landmarks

        return lambda: match_planar_landmarks(source_xy_m, target_xy_m, rms_tolerance_m,
                                              permutation_budget=permutation_budget)

    def _prepare_export_posed_glb(self, *, asset_ref, root_names, pivot_m, axis, angle_deg, translation_m):
        from .glb_pose import export_posed_glb

        asset = self._store.get_asset(asset_ref)
        source = self._store.surface_bytes(asset)
        return lambda: export_posed_glb(asset, source, root_names, pivot_m, axis, angle_deg, translation_m)

    def _prepare_translation_sweep(self, *, moving_entity_id, fixed_entity_id, displacement_m,
                                   moving_part_id=None, fixed_part_id=None, start_offset_m=(0, 0, 0),
                                   max_cells=100_000, triangle_budget=100_000, branch=_OMITTED, step=_OMITTED):
        from .translation_sweep import query_translation_sweep

        branch, step, world, _ = self._snapshot(branch, step)
        targets = {moving_entity_id, fixed_entity_id}
        refs = {e["geometry_ref"] for e in world["entities"] if e["id"] in targets and e.get("geometry_ref")}
        assets = {ref: self._store.indexed_asset(ref, self._lock, include_surface=True) for ref in refs}

        def source_loader(ref):
            with self._lock:
                return self._store.surface_bytes(assets[ref])

        def query():
            result = query_translation_sweep(world, moving_entity_id, fixed_entity_id, displacement_m,
                                             moving_part_id=moving_part_id, fixed_part_id=fixed_part_id,
                                             start_offset_m=start_offset_m, max_cells=max_cells,
                                             triangle_budget=triangle_budget, geometry_assets=assets,
                                             source_loader=source_loader)
            return {"branch": branch, "step": step, **result}

        return query

    def _analyze_geometry_components(self, asset_ref, part_id, *, component_id=None,
                                     component_offset=0, component_limit=64,
                                     face_offset=0, face_limit=64, triangle_budget=100_000, include_triangles=False):
        asset = self._store.get_asset(asset_ref)
        source_ref = asset.get("source_blob_ref")
        source_bytes = self._store.get_geometry_blob(source_ref) if source_ref else b""
        return analyze_connected_components(
            asset, source_bytes, part_id, component_id=component_id,
            component_offset=component_offset, component_limit=component_limit,
            face_offset=face_offset, face_limit=face_limit, triangle_budget=triangle_budget,
            include_triangles=include_triangles,
        )

    def _prepare_query_entity_bounds(self, *, entity_id, part_id=None,
                                     branch=_OMITTED, step=_OMITTED):
        branch, step, world, _ = self._snapshot(branch, step)
        assets = self._world_assets(world)

        def query():
            def source_loader(asset):
                with self._lock:
                    return self._store.surface_bytes(asset)
            result = query_entity_bounds(world, entity_id, part_id=part_id, geometry_assets=assets,
                                         source_loader=source_loader)
            return {"branch": branch, "step": step, **result}

        return query

    def _prepare_query_point_to_part(self, *, entity_id, part_id, point_m,
                                     triangle_budget=1_000_000, max_cells=1_000_000, threshold_m=None,
                                     branch=_OMITTED, step=_OMITTED):
        branch, step, world, _ = self._snapshot(branch, step)
        world = geometry_world(world)
        entity = next((item for item in world["entities"] if item["id"] == entity_id), None)
        if entity is None:
            raise WorldError(f"unknown entity_id in {branch} step {step}: {entity_id}")
        asset_ref = entity.get("geometry_ref")
        if not asset_ref:
            raise WorldError("query_point_to_part requires an entity with a geometry asset")
        if not isinstance(part_id, str) or not part_id:
            raise WorldError("part_id must be a non-empty string")
        asset = self._store.indexed_asset(asset_ref, self._lock, part_ids=[part_id], include_surface=True)
        source_ref = asset.get("source_blob_ref")

        def source_bytes():
            with self._lock:
                return self._store.get_geometry_blob(source_ref) if source_ref else b""

        def query(suspend):
            return query_point_to_part(
                asset, source_bytes, part_id, point_m,
                translation_m=entity["translation_m"], rotation_axes=entity.get("rotation_axes", IDENTITY),
                triangle_budget=triangle_budget,
                max_cells=max_cells, threshold_m=threshold_m, _suspend=suspend,
            )

        return self._adaptive_query({"branch": branch, "step": step, "entity_id": entity_id,
                                     "world_version": world["version"]}, query)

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

    def _read_geometry_asset(self, asset_ref, *, part_id=_OMITTED, depth=0, morton=0,
                             branch=_OMITTED, include_surface=True, surface_offset=0, surface_limit=64):
        if branch is not _OMITTED and branch not in self._store.branches():
            raise WorldError(f"unknown branch: {branch}")
        if type(include_surface) is not bool:
            raise WorldError("include_surface must be a boolean")
        if part_id is _OMITTED:
            if type(depth) is not int or type(morton) is not int or depth != 0 or morton != 0:
                raise WorldError("a node address requires part_id")
            return self._store.get_asset(asset_ref)
        return self._store.read_octree_node(asset_ref, part_id, depth, morton,
                                            include_surface=include_surface,
                                            surface_offset=surface_offset, surface_limit=surface_limit)

    def _resolve_region(self, entity_id, *, branch=_OMITTED, step=_OMITTED,
                        part_id=_OMITTED, depth=_OMITTED, morton=_OMITTED):
        branch, step, world, _ = self._snapshot(branch, step)
        entity = next((item for item in world["entities"] if item["id"] == entity_id), None)
        if entity is None or entity.get("kind") == "assembly":
            raise WorldError(f"unknown entity_id in {branch} step {step}: {entity_id}")
        axes, shift = world_poses(world)[entity_id]
        asset_ref = entity.get("geometry_ref")
        node, children, parts = None, [], []
        if part_id is _OMITTED:
            if depth is not _OMITTED or morton is not _OMITTED:
                raise WorldError("a node address requires part_id")
            if asset_ref:
                parts = self._store.region_parts(asset_ref)
                bounds = entity["local_bounds_m"]
            else:
                bounds = cube_local_bounds_m(world, entity)
        else:
            if not asset_ref:
                raise WorldError("this cube has no octree parts")
            address = self._store.read_octree_node(asset_ref, part_id, 0 if depth is _OMITTED else depth,
                                                   0 if morton is _OMITTED else morton,
                                                   include_surface=False)
            node, children = address["node"], address["children"]
            parts = self._store.region_parts(asset_ref, part_id)
            lower = node["origin_m"]
            bounds = {"min": lower, "max": [value + node["size_m"] for value in lower]}
        world_bounds = placed_bounds(bounds, axes, shift)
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
