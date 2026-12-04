"""Execute cube operations, navigate editing history and replay saved results."""

from copy import deepcopy
from collections import OrderedDict
from contextlib import contextmanager, nullcontext
from functools import lru_cache
from hashlib import sha256
import json
from threading import Lock, RLock
from uuid import uuid4

from ..geometry.editing.operations import WorldVersionConflict, create_assembly, reparent_entity
from .handlers.asset_editing import AssetEditingHandlers
from .handlers.instances import InstanceHandlers
from .handlers.motion import MotionHandlers
from .handlers.cell_tools import CellToolHandlers
from .handlers.entity_queries import EntityQueryHandlers
from .handlers.measurements import MeasurementHandlers
from .handlers.region_focus import RegionFocusHandlers
from .handlers.adaptive_queries import AdaptiveQueryHandlers
from .handlers.surface_observation import SurfaceObservationHandlers
from .sentinels import _OMITTED
from ..geometry.queries.geometry_components import build_component_index, component_index_page
from ..geometry.queries.geometry_area import measure_source_surface_area
from .. import importers
from ..visualization import render
from ..persistence.records import step_changed
from .project_precision import ProjectPrecisionError, apply_project_precision
from ..persistence.store import BranchStore
from ..protocol.tools import DEFAULT_VIEWS, TOOL_REGISTRY
from ..geometry.assets.volume import effective_import_report, legacy_report_corrections
from ..core.errors import WorldError
from ..core.geometry_reads import current_geometry_reads, geometry_read_scope
from ..core.operation_events import with_operation_progress
from ..core.world import DEFAULT_CELL_SIZE_M, assembly_members, subtree_entity_ids, validate_world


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
    if tool == "import_model":
        # Older HTTP receipts stored the expanded default and lost whether the caller supplied it.
        request.append("caller_args")
    try:
        key = json.dumps(request, sort_keys=True, separators=(",", ":"), allow_nan=False)
        if json.loads(key) != request:
            raise ValueError("non-JSON value")
    except (ValueError, TypeError, RecursionError) as exc:
        raise CallError("invalid_request", "keyed tool requests require finite JSON values") from exc
    return key


def _matches_receipt(key, previous_key):
    if key == previous_key:
        return True
    if not key.startswith('["import_model",') or not previous_key.startswith('["import_model",'):
        return False
    request, previous = json.loads(key), json.loads(previous_key)
    if len(previous) != 7 or not isinstance(previous[4], dict) or not isinstance(request[4], dict):
        return False
    if "voxel_size_m" not in request[4]:
        previous[4].pop("voxel_size_m", None)
    previous.append("caller_args")
    return json.dumps(previous, sort_keys=True, separators=(",", ":")) == key


class Session(MotionHandlers, EntityQueryHandlers, MeasurementHandlers, CellToolHandlers, RegionFocusHandlers,
              AdaptiveQueryHandlers, SurfaceObservationHandlers, AssetEditingHandlers, InstanceHandlers):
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
        self._volume_lock = Lock()
        self._cached_indexed_volume = lru_cache(maxsize=32)(self._compute_indexed_volume)
        self._cell_measurement_cache = OrderedDict()
        self._component_indexes = OrderedDict()
        self._cell_measurement_cache_events = 0
        self._cell_measurement_cache_lock = Lock()
        self._pending_queries = OrderedDict()
        self._pending_cell_queries = OrderedDict()
        self._clearance_face_pairs = OrderedDict()
        self._point_distance_bounds = OrderedDict()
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
        with self._surface_area_lock, self._volume_lock, self._lock:
            self._cached_surface_area.cache_clear()
            self._cached_indexed_volume.cache_clear()
            self._component_indexes.clear()
            self._pending_queries.clear()
            self._pending_cell_queries.clear()
            self._clearance_face_pairs.clear()
            self._point_distance_bounds.clear()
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

    @geometry_read_scope()
    @with_operation_progress
    def invoke(self, tool, args, source_message="", expected_revision=None, *,
               call_id=None, tool_version=1, branch=None, session_id=None, workspace_handler=None, observe=None,
               progress=None):
        """Atomically commit writes and their receipts. Render bound snapshots outside the lock."""
        entry = TOOL_REGISTRY.get(tool) if isinstance(tool, str) else None
        session_write = entry is not None and not entry.read_only and entry.scope == "session"
        measured = entry is not None and (
            (entry.read_only and (tool.startswith(("geometry-", "motion-", "query_", "model-export-"))
                                  or tool in ("resume_geometry_query", "resolve_region", "analyze_geometry_components",
                                              "read_geometry_asset", "list_geometry_parts")))
            or tool in ("import_model", "model-prepare-surface-index", "geometry-clip-cells",
                        "geometry-extrude-cells", "geometry-refine-region", "geometry-split-part", "geometry-offset-planar-patch",
                        "geometry-edit-linked-profiles")
            or (tool == "geometry-rotate" and isinstance(args, dict) and "pivot_evidence" in args))

        def attach_reads():
            if not measured:
                return
            result = response["result"]
            reads = current_geometry_reads.get()
            if tool in ("resolve_region", "read_geometry_asset"):
                # Region focus, manifests and addressed node records are compared by value.
                response["geometry_reads"] = reads.receipt(result, args)
                return
            if response["status"] == "ok":
                # Keep cached kernel results and stored asset manifests immutable.
                result = response["result"] = dict(result)
                result["geometry_reads"] = reads.receipt(result, args)
                # This legacy field counts reconstructed part faces, including repeated loads.
                # A raw blob with no observed decoder has no established triangle count.
                result["source_triangle_reads"] = (None if reads.source_blob_reads and not reads.source_scene_decodes
                                                   else reads.source_mesh_faces_loaded)
            else:
                response["geometry_reads"] = reads.receipt(result, args)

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
                        if _matches_receipt(key, previous_key):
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
                args = apply_project_precision(tool, args, self._store.db)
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
                if (entry.effect == "asset_write" and "base_version" in args and "base_version" not in entry.properties
                        and "step" in entry.properties):
                    raise CallError("invalid_request", "This operation creates a separate asset. Pass branch and step "
                                    "to select an input snapshot. Use base_version when editing the world.")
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
                if isinstance(exc, ProjectPrecisionError):
                    receipt_key = None
            else:
                response["status"] = "ok"
            response["state"] = self._state()
            if deferred_read is None:
                attach_reads()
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
            attach_reads()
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
        from ..geometry.editing.operations import select_top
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

    def _world_assets(self, world, entity_ids=None):
        references = {entity["geometry_ref"] for entity in world["entities"]
                      if entity.get("geometry_ref") and (entity_ids is None or entity["id"] in entity_ids)}
        return {reference: self._store.get_asset(reference) for reference in sorted(references)}

    def _import_model_asset(self, source_path, voxel_size_m=DEFAULT_CELL_SIZE_M, part_ids=None,
                            local_refinement=None, projection_grids=None):
        from ..geometry.io.prismatic_profile import profile_summary

        faces = {}
        manifest, source_bytes = importers.import_model(source_path, voxel_size_m, part_ids, surface_faces=faces,
                                                       local_refinement=local_refinement, projection_grids=projection_grids)
        self._store.put_geometry_blob(manifest["source_blob_ref"], source_bytes)
        inserted = self._store.put_asset(manifest["asset_ref"], manifest, surface_faces=faces)
        if inserted:
            self.revision += 1
        return {
            "asset_ref": manifest["asset_ref"],
            "kind": manifest["kind"],
            "source": manifest["source"],
            "voxel_size_m": manifest["voxel_size_m"],
            "finest_cell_size_m": manifest["finest_cell_size_m"],
            "bounds_m": manifest["bounds_m"],
            "import_report": manifest["import_report"],
            "parts": [{"part_id": part["part_id"], "triangle_count": part["triangle_count"],
                       **({"radial_bounds": {"coordinate_space": "asset_local", **part["radial_bounds"]}}
                          if "radial_bounds" in part else {}),
                       **({"prismatic_profile_summary": profile_summary(part["prismatic_profile"])}
                          if "prismatic_profile" in part else {}),
                       "closed_mesh": part["closed_mesh"], "occupancy_semantics": part["occupancy_semantics"],
                       "voxel_count": part["octree"]["occupied_cells"],
                       "octree_node_count": len(part["octree"]["nodes"]),
                       **({"projection_grids": [{k: grid[k] for k in ("axis", "kind", "pitch_m", "encoding")}
                                                for grid in part["projection_grids"]]} if "projection_grids" in part else {}),
                       "bounds_m": part["bounds_m"]} for part in manifest["parts"]],
        }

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
        from ..geometry.assets.native_geometry import generate_plate_asset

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
        from ..geometry.assets.native_geometry import plate_hole_changes, set_plate_hole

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
        from ..geometry.io.mesh_export import export_mesh

        branch, step, world, _ = self._snapshot(branch, step)
        assets = {}

        def load_asset(ref):
            with self._lock:
                if ref not in assets:
                    if options.get("surface") in ("source", "indexed"):
                        assets[ref] = self._store.indexed_asset(ref, self._lock, part_ids=options.get("part_ids"))
                    else:
                        assets[ref] = self._store.get_asset(ref)
            return assets[ref]

        def source_loader(ref):
            with self._lock:
                return self._store.surface_bytes(assets[ref])

        return lambda: {"branch": branch, "step": step, **export_mesh(world, load_asset, source_loader=source_loader,
                                                                       **options)}

    def _inspect_planar_patch(self, *, entity_id, part_id, seed_face_id, branch=_OMITTED, step=_OMITTED,
                              surface_policy="source_mesh", **options):
        from ..geometry.editing.planar_patch import inspect_planar_patch

        _, entity, context = self._measurement_target(entity_id, branch, step)
        if not entity.get("geometry_ref"):
            raise WorldError("planar patch inspection requires an instance with source geometry")
        if surface_policy not in ("indexed_only", "source_mesh"):
            raise WorldError("surface_policy must be indexed_only or source_mesh")
        asset = self._store.indexed_asset(entity["geometry_ref"], self._lock, part_ids=[part_id], include_surface=True)
        source = None if surface_policy == "indexed_only" else self._store.surface_bytes(asset)
        return lambda: {**context, "rotation_axes": entity.get("rotation_axes", [1, 2, 3]), "surface_policy": surface_policy,
                        **inspect_planar_patch(asset, source, part_id, seed_face_id, **options)}

    def _compute_surface_area(self, asset_ref, part_id):
        with self._lock:
            asset = self._store.indexed_asset(asset_ref, self._lock, part_ids=[part_id])
            if not asset["parts"]:
                raise WorldError(f"unknown part_id: {part_id}")
            if not asset.get("source_blob_ref") and asset.get("source", {}).get("format") != "angrid_native":
                raise WorldError("geometry-measure-surface-area requires a hash-verified source mesh")
            source_bytes = self._store.surface_bytes(asset)
        return measure_source_surface_area(asset, asset["parts"][0], source_bytes)

    def _list_geometry_parts(self, asset_ref, offset=0, limit=100):
        return self._store.inventory_page(asset_ref, offset, limit)

    def _prepare_surface_index(self, asset_ref):
        built = self._store.ensure_surface_face_index(asset_ref)
        if built:
            self.revision += 1
        return {"asset_ref": asset_ref, "index_ready": True, "index_built": built}

    def _list_findings(self, *, branch=_OMITTED, step=_OMITTED):
        position = None if branch is _OMITTED and step is _OMITTED else self._snapshot_position(branch, step)
        return {"findings": self._store.findings(position)}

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
        self._store.put_finding(finding)
        self.revision += 1
        return finding

    def _prepare_geometry_survey_levels(self, *, entity_id, part_id, axis="z", range_m=None,
                                       max_cells=100_000, triangle_budget=100_000,
                                       branch=_OMITTED, step=_OMITTED, surface_policy="source_mesh"):
        from ..geometry.queries.surface_levels import survey_surface_levels

        _, entity, context = self._measurement_target(entity_id, branch, step)
        if not entity.get("geometry_ref"):
            raise WorldError("surface levels require a geometry asset")
        asset = self._store.indexed_asset(entity["geometry_ref"], self._lock, part_ids=[part_id], include_surface=True)

        def query():
            with self._lock:
                source = self._store.surface_bytes(asset) if surface_policy == "source_mesh" else None
            return {**context, **survey_surface_levels(asset, source, part_id, axis=axis, range_m=range_m,
                                                       max_cells=max_cells, triangle_budget=triangle_budget,
                                                       surface_policy=surface_policy)}

        return query

    def _prepare_geometry_analyze_recesses(self, *, asset_ref, part_id, top_z_m=None, triangle_budget=100_000):
        from ..geometry.queries.surface_recesses import analyze_surface_recesses

        asset = self._store.get_asset(asset_ref)
        source = self._store.surface_bytes(asset)
        return lambda: analyze_surface_recesses(asset, source, part_id, top_z_m=top_z_m,
                                                triangle_budget=triangle_budget)

    def _prepare_match_planar_landmarks(self, *, source_xy_m, target_xy_m, rms_tolerance_m, permutation_budget=720):
        from ..geometry.editing.planar_registration import match_planar_landmarks

        return lambda: match_planar_landmarks(source_xy_m, target_xy_m, rms_tolerance_m,
                                              permutation_budget=permutation_budget)

    def _prepare_export_posed_glb(self, *, asset_ref, root_names, pivot_m, axis, angle_deg, translation_m):
        from ..geometry.io.glb_pose import export_posed_glb

        asset = self._store.get_asset(asset_ref)
        source = self._store.surface_bytes(asset)
        return lambda: export_posed_glb(asset, source, root_names, pivot_m, axis, angle_deg, translation_m)

    def _analyze_geometry_components(self, asset_ref, part_id, *, component_id=None,
                                     component_offset=0, component_limit=64,
                                     face_offset=0, face_limit=64, triangle_budget=100_000, include_triangles=False):
        if not isinstance(asset_ref, str) or not asset_ref:
            raise WorldError("asset_ref must be a non-empty string")

        def load_index(budget):
            key = (asset_ref, part_id)
            index = self._component_indexes.get(key)
            reads = current_geometry_reads.get()
            if reads is not None:
                reads.component_index_cache_hit = index is not None
            if index is not None:
                self._component_indexes.move_to_end(key)
                return index
            asset = self._store.get_asset(asset_ref)
            source_ref = asset.get("source_blob_ref")
            source_bytes = self._store.get_geometry_blob(source_ref) if source_ref else b""
            index = build_component_index(asset, source_bytes, part_id, budget)
            # All accesses here run under the session's invoke lock.
            limit = 32 * 1024 * 1024
            if index["index_bytes"] <= limit:
                self._component_indexes[key] = index
                while (len(self._component_indexes) > 8 or
                       sum(entry["index_bytes"] for entry in self._component_indexes.values()) > limit):
                    self._component_indexes.popitem(last=False)
            return index

        return component_index_page(
            part_id, load_index, component_id=component_id,
            component_offset=component_offset, component_limit=component_limit,
            face_offset=face_offset, face_limit=face_limit, triangle_budget=triangle_budget,
            include_triangles=include_triangles,
        )

    def _generate_chair_asset(self, **args):
        from ..generators.chair import generate_chair_asset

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

    def _prepare_spatial_queries(self, asset_ref, part_id, operations):
        from ..geometry.backends import PartQueries

        if not isinstance(operations, list) or not operations:
            raise WorldError("operations must be a non-empty array")
        operations = deepcopy(operations)
        for i, operation in enumerate(operations):
            if not isinstance(operation, dict) or not isinstance(operation.get("op"), str):
                raise WorldError(f"operation {i} requires an op name")
            if "events" in operation:
                raise WorldError("events is an internal traversal collector")
        queries = PartQueries.from_store(self._store, asset_ref, part_id)
        # Capture indexed source faces under the session lock. The CPU-heavy work below
        # only uses immutable local arrays, even when another caller edits the document.
        if any(op["op"] in ("signed-distance", "dual-contour", "rank-points") for op in operations):
            _ = queries.triangles

        def evaluate():
            results = []
            for i, operation in enumerate(operations):
                try:
                    result = queries.run(operation)
                except (ValueError, TypeError, KeyError, ArithmeticError, RuntimeError) as exc:
                    raise WorldError(f"operation {i} ({operation['op']}): {exc}") from exc
                results.append({"op": operation["op"], "result": result})
            return {"asset_ref": asset_ref, "part_id": part_id, "coordinate_space": "asset_local",
                    "operations": results}

        return evaluate

    def _prepare_capture(self, *, branch=_OMITTED, step=_OMITTED, views=_OMITTED, layout="separate",
                         entity_id=_OMITTED, part_id=_OMITTED,
                         width=render.DEFAULT_IMAGE_SIZE, height=render.DEFAULT_IMAGE_SIZE):
        """Bind branch, historical world and selection together while holding the session lock."""
        if layout not in ("separate", "sheet"):
            raise WorldError("layout must be separate or sheet")
        if views is _OMITTED:
            views = list(render.SHEET_VIEWS if layout == "sheet" else DEFAULT_VIEWS)
        if (not isinstance(views, list) or not 1 <= len(views) <= len(render.VIEW_NAMES)
                or any(view not in render.VIEW_NAMES for view in views) or len(set(views)) != len(views)):
            raise WorldError("views must be a non-empty array of distinct supported view names")
        if any(type(n) is not int or not render.MIN_IMAGE_SIZE <= n <= render.MAX_IMAGE_SIZE for n in (width, height)):
            raise WorldError(f"width and height must be integers between {render.MIN_IMAGE_SIZE} and {render.MAX_IMAGE_SIZE}")
        views = views.copy()
        branch, step, world, selection = self._snapshot(branch, step)
        entity_ids = None
        options = {}
        target = {}
        if entity_id is not _OMITTED:
            entity_ids = subtree_entity_ids(world, [entity_id])
            target = {"entity_id": entity_id}
            if part_id is not _OMITTED:
                entity = next(entity for entity in world["entities"] if entity["id"] == entity_id)
                if not entity.get("geometry_ref") or not isinstance(part_id, str) or not part_id:
                    raise WorldError("part_id must identify a part of a geometry instance")
                entity_ids = {entity_id}
                options["part_id"] = part_id
                target.update(part_id=part_id, asset_ref=entity["geometry_ref"])
            options["entity_ids"] = entity_ids
        elif part_id is not _OMITTED:
            raise WorldError("part_id requires entity_id")
        geometry_assets = self._world_assets(world, entity_ids)
        if geometry_assets:
            options["geometry_assets"] = geometry_assets
        if layout == "sheet":
            options["layout"] = layout

        def capture():
            images = render.render_views(world, selection, views, width, height, **options)
            return {"branch": branch, "step": step, "world_version": world["version"], "images": images,
                    **({"target": target} if target else {})}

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
