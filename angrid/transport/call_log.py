"""Workspace-local execution journal, independent of editable world history."""

from datetime import datetime, timezone
from itertools import islice
import json
import logging
import math
import sqlite3
from threading import Lock
from time import monotonic

from ..protocol.tools import tool_title
from ..geometry.assets.voxel_assets import MAX_OCTREE_DEPTH
from .event_keyframes import EventKeyframes
from .review_decision import review_decision
from .review_asset import add_asset_observation
from .review_evidence import add_paired_search_summary, evidence_text, rotation_evidence, vector
from .review_selection import request_cell_selections, result_cell_selection


EVENT_CHUNK_SIZE = 256


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def correlation_id(value):
    return (value if isinstance(value, str) and 0 < len(value) <= 128
            and value.isascii() and value.isprintable() and value.strip() else None)


def summary(value, *, result_preview=False):
    """Bound the total work, stored payload and binary material in a call preview."""
    remaining = 120

    def visit(item, depth):
        nonlocal remaining
        remaining -= 1
        if isinstance(item, str):
            return item if len(item) <= 384 else item[:384] + "…"
        if not isinstance(item, (list, dict)):
            return item
        if depth >= 5 or remaining <= 0:
            return {"omitted_items": len(item)}
        if isinstance(item, list):
            result = []
            for child in islice(item, 6):
                if remaining <= 0:
                    break
                result.append(visit(child, depth + 1))
            if len(result) < len(item):
                result.append({"omitted_items": len(item) - len(result)})
            return result
        result = {}
        fields = islice(item.items(), 48)
        if result_preview:
            # Preserve measurements, verdicts and small witness coordinates before
            # sampled contours/meshes spend the remaining recursive preview budget.
            def priority(field):
                child = field[1]
                if not isinstance(child, (list, dict)):
                    return 0
                if isinstance(child, list) and len(child) <= 4 and all(
                        not isinstance(v, (list, dict)) for v in child):
                    return 1
                return 2 if isinstance(child, dict) else 3

            fields = sorted(islice(item.items(), 96), key=priority)[:48]
        for key, child in fields:
            if remaining <= 0:
                break
            if key in ("data", "content_base64", "blob") and isinstance(child, str):
                result[key] = {"omitted_characters": len(child)}
            elif key in ("entities", "nodes", "changes", "geometry_assets") and isinstance(child, (list, dict)):
                result[key] = {"count": len(child)}
            else:
                result[key[:160]] = visit(child, depth + 1)
        omitted = len(item) - len(result)
        if omitted:
            result["omitted_fields"] = omitted
        return result

    return visit(value, 0)


def _spatial_scopes(operations):
    """Keep each operation's coverage visible when the shared preview budget runs out."""
    scopes = {}
    for index, entry in enumerate(operations[:16]):
        result = entry["result"]
        row = {"op": entry["op"]}
        for key in ("complete", "stop_reason", "visited_nodes", "candidate_count", "threshold_m",
                    "corner_decisions", "exact_fallbacks", "geometry_basis", "topology_certified",
                    "grid_pitch_m", "resolution", "unique_nodes", "logical_nodes", "backend", "native_version"):
            if key in result:
                row[key] = result[key]
        for key, label in (("certified", "verified_candidates"), ("results", "tested_points"),
                           ("states", "material_samples"), ("cells", "selected_cells"), ("frontier", "pending_regions"),
                           ("intervals", "positive_length_intervals")):
            if isinstance(result.get(key), list):
                row[label] = len(result[key])
        scopes[str(index)] = row
    return {"operation_scopes": scopes, "operation_count": len(operations),
            "omitted_operation_scopes": len(operations) - len(scopes)}


def cursor(state):
    if state is None:
        return None
    return {key: state[key] for key in ("branch", "head", "tip", "revision", "world_version")}


def _located_event(event, metadata):
    """Expand the constant tree/pose descriptors only for events a viewer actually reads."""
    descriptors = metadata.get("targets", [])
    if not descriptors:
        return event
    return {**event, "targets": _event_references(event, descriptors, locate=True)}


def _event_references(event, descriptors, *, locate=False):
    references = event.get("targets")
    if references is None:
        references = [{key: event[key] for key in ("depth", "morton", "state") if key in event}]
    targets = []
    for index, reference in enumerate(references):
        if not isinstance(reference, dict):
            continue
        descriptor = next((d for d in descriptors if isinstance(d, dict) and
                           d.get("role") == reference.get("role")), None)
        if descriptor is None and index < len(descriptors) and isinstance(descriptors[index], dict):
            descriptor = descriptors[index]
        if descriptor is None and len(descriptors) == 1:
            descriptor = descriptors[0]
        target = {key: reference[key] for key in ("entity_id", "part_id", "role", "depth", "morton", "state")
                  if key in reference}
        if locate and descriptor:
            target = {**descriptor, **target}
        targets.append(target)
    return targets


def _progress_snapshot(record):
    meta = record.get("progress", {}).get("metadata", {})
    if isinstance(meta.get("branch"), str) and type(meta.get("step")) is int:
        return {key: meta[key] for key in ("branch", "step", "world_version") if key in meta}
    return None


def _observation_cell(cell):
    if not isinstance(cell, dict):
        return False
    depth, morton = cell.get("depth"), cell.get("morton")
    return (type(depth) is int and 0 <= depth <= MAX_OCTREE_DEPTH and
            type(morton) is int and 0 <= morton < 8**depth and
            cell.get("state") in ("mixed", "solid", "boundary", "unknown", "empty"))


def review_geometry(result):
    """Retain bounded, renderable witnesses outside the compact result preview."""
    if not isinstance(result, dict):
        return None
    geometry = {"points": [], "segments": [], "polygons": [], "xy_segments": []}
    remaining = 8192
    omitted_vertices = 0

    def vector(value, dimensions):
        return (isinstance(value, (list, tuple)) and len(value) == dimensions
                and all(type(coordinate) in (int, float) and math.isfinite(coordinate)
                        for coordinate in value))

    def add_polygon(value):
        nonlocal remaining, omitted_vertices
        if not isinstance(value, list) or not value or not all(vector(point, 3) for point in value):
            return
        if len(value) > remaining:
            omitted_vertices += len(value)
            return
        points = [[float(coordinate) for coordinate in point] for point in value]
        remaining -= len(points)
        if len(points) == 1:
            geometry["points"].append(points[0])
        elif len(points) == 2:
            geometry["segments"].append(points)
        else:
            geometry["polygons"].append(points)

    def add_witness(witness):
        if not isinstance(witness, dict):
            return
        add_polygon(witness.get("witness_points_m"))
        add_polygon(witness.get("points_m"))
        add_polygon(witness.get("polygon_m"))
        point = witness.get("point_m")
        if vector(point, 3):
            add_polygon([point])

    add_witness(result.get("boundary_witness"))
    for key in ("evidence", "witness", "support_witness", "end_area_witness", "penetration_witness",
                "transverse_witness"):
        add_witness(result.get(key))
    nearest = result.get("nearest_point_world_m")
    if vector(nearest, 3):
        add_polygon([nearest])

    segments = result.get("segments")
    if isinstance(segments, list):
        for segment in segments:
            if isinstance(segment, dict):
                add_polygon(segment.get("points_m"))

    origin = result.get("plane_point_m")
    axis_u = result.get("axis_u")
    axis_v = result.get("axis_v")
    if vector(origin, 3) and vector(axis_u, 3) and vector(axis_v, 3):
        outside_witness = result.get("outside_witness_uv_m")
        if vector(outside_witness, 2):
            point = [origin[axis] + axis_u[axis] * outside_witness[0] + axis_v[axis] * outside_witness[1]
                     for axis in range(3)]
            add_polygon([point])
        for key in ("covered_regions", "uncovered_regions"):
            regions = result.get(key)
            if not isinstance(regions, list):
                continue
            for region in regions:
                exterior = region.get("exterior_uv_m") if isinstance(region, dict) else None
                if not isinstance(exterior, list) or not all(vector(point, 2) for point in exterior):
                    continue
                polygon = [[origin[axis] + axis_u[axis] * point[0] + axis_v[axis] * point[1]
                            for axis in range(3)] for point in exterior]
                add_polygon(polygon)
                holes = region.get("holes_uv_m", [])
                if isinstance(holes, list):
                    for hole in holes:
                        if isinstance(hole, list) and all(vector(point, 2) for point in hole):
                            add_polygon([[origin[axis] + axis_u[axis] * point[0] + axis_v[axis] * point[1]
                                          for axis in range(3)] for point in hole])

    witness = result.get("witness")
    if result.get("metric") == "xy_projection_boundary_to_segment_distance" and isinstance(witness, dict):
        start = witness.get("triangle_point_xy_m")
        end = witness.get("gate_point_xy_m")
        if vector(start, 2) and vector(end, 2):
            geometry["xy_segments"].append([list(start), list(end)])

    if omitted_vertices:
        geometry["omitted_vertices"] = omitted_vertices
    return geometry if any(geometry[key] for key in ("points", "segments", "polygons", "xy_segments")) else None


def visualization_receipt(tool, args, result, before, *, call_id=None, failed=False, running=False,
                          operation_trace=None):
    """Describe the scene evidence available for one tool invocation."""
    args = args if isinstance(args, dict) else {}
    result = result if isinstance(result, dict) else {}
    evidence_result = result
    step_receipt = result.get("step")
    if tool == "geometry-refine-region" and isinstance(step_receipt, dict):
        edit_report = step_receipt.get("geometry_edit")
        if isinstance(edit_report, dict):
            evidence_result = edit_report
    before = before if isinstance(before, dict) else {}

    branch = result.get("branch") if isinstance(result.get("branch"), str) else args.get("branch")
    step = result.get("step") if type(result.get("step")) is int else args.get("step")
    if type(step) is not int and isinstance(result.get("step"), dict):
        step = result["step"].get("step")
    if not isinstance(branch, str):
        branch = before.get("branch")
    if type(step) is not int:
        step = before.get("head")
    world_version = result.get("world_version")
    if type(world_version) is not int:
        world_version = before.get("world_version")

    snapshot = None
    if isinstance(branch, str) and type(step) is int:
        snapshot = {"branch": branch, "step": step,
                    **({"world_version": world_version} if type(world_version) is int else {})}

    targets = []

    def add_target(entity_id, part_id=None, role="subject", depth=None, morton=None):
        if not isinstance(entity_id, str) or not entity_id:
            return
        target = {"entity_id": entity_id, "role": role}
        if isinstance(part_id, str) and part_id:
            target["part_id"] = part_id
        if type(depth) is int and depth >= 0:
            target["depth"] = depth
        if type(morton) is int and morton >= 0:
            target["morton"] = morton
        if target not in targets:
            targets.append(target)

    for role, key in (("moving", "moving"), ("obstacle", "obstacles")):
        members = args.get(key)
        if isinstance(members, list):
            for member in members:
                if isinstance(member, dict):
                    add_target(member.get("entity_id"), member.get("part_id"), role)

    for key in ("address", "surface_a", "surface_b"):
        address = args.get(key)
        if isinstance(address, dict):
            add_target(address.get("entity_id"), address.get("part_id"), "surface",
                       address.get("depth"), address.get("morton"))

    entity_id = args.get("entity_id")
    part_ids = args.get("part_ids")
    if isinstance(args.get("part_id"), str):
        part_ids = [args["part_id"]]
    if isinstance(entity_id, str):
        if isinstance(part_ids, list) and part_ids:
            for part_id in part_ids:
                add_target(entity_id, part_id, "subject", args.get("depth"), args.get("morton"))
        else:
            add_target(entity_id, role="subject")
    for key in ("entity_ids", "ids"):
        values = args.get(key)
        if isinstance(values, list):
            for value in values:
                add_target(value)

    for entity_key, part_key in (("entity_a_id", "part_a_id"), ("entity_b_id", "part_b_id"),
                                 ("moving_entity_id", "moving_part_id"),
                                 ("fixed_entity_id", "fixed_part_id")):
        add_target(args.get(entity_key), args.get(part_key), "surface")

    if not targets:
        add_target(result.get("entity_id"), result.get("part_id"), "subject",
                   result.get("depth"), result.get("morton"))

    receipt = {"schema_version": 1, "kind": "operation", "snapshot": snapshot,
               "outcome": "failed" if failed else "running" if running else "completed", "targets": targets}

    if operation_trace is not None:
        receipt["operation_trace"] = operation_trace
        if operation_trace.get("passage"):
            receipt["outcome"] = "unresolved" if result.get("status") == "unresolved" else "completed"
        else:
            receipt["outcome"] = "recursive" if operation_trace["traversal_complete"] else "unresolved"
        add_target(operation_trace.get("entity_id"), operation_trace.get("part_id"))
    elif tool == "motion-check-rotation" and not running:
        if failed:
            receipt.update(kind="rotation_sweep", outcome="failed")
        else:
            receipt.update(rotation_evidence(args, result, call_id))

    elif tool == "geometry-observe-cells" and not running:
        cells = evidence_result.get("cells")
        if isinstance(cells, list):
            receipt.update(kind="octree_observation",
                           outcome="recursive" if evidence_result.get("complete") is not False else "unresolved")
            receipt["cells"] = [{"entity_id": args.get("entity_id"), "part_id": args.get("part_id"), **{
                key: cell.get(key) for key in (
                    "depth", "morton", "state", "stored", "origin_m", "size_m", "bounds_m")}}
                for cell in cells[:4096] if _observation_cell(cell)]
            total = evidence_result.get("returned_nodes")
            if type(total) is int and total > len(receipt["cells"]):
                receipt["omitted_cells"] = total - len(receipt["cells"])
            receipt["recursion"] = {key: evidence_result.get(key) for key in (
                "requested", "resolved_root", "target_depth", "tree_max_depth", "returned_nodes",
                "complete", "stop_reason", "frontier", "level_summary", "node_reads")}
            resolved_root = evidence_result.get("resolved_root")
            if isinstance(resolved_root, dict):
                for target in receipt["targets"]:
                    if target.get("entity_id") == args.get("entity_id") and target.get("part_id") == args.get("part_id"):
                        for key in ("depth", "morton"):
                            if type(resolved_root.get(key)) is int:
                                target[key] = resolved_root[key]

    elif tool == "geometry-refine-region" and not running and not failed:
        region = args.get("region_m")
        if isinstance(region, list) and len(region) == 2:
            met_resolution = evidence_result.get("met_surface_resolution")
            receipt.update(kind="octree_refinement",
                           outcome="refined" if met_resolution is True else
                           "unresolved" if met_resolution is False else "unavailable")
            receipt["region_m"] = region
            for target in receipt["targets"]:
                target["local_bounds_m"] = {"min": region[0], "max": region[1]}
            receipt["recursion"] = {key: evidence_result.get(key) for key in (
                "target_cell_size_m", "max_boundary_cell_size_m", "visited_nodes", "splits",
                "met_surface_resolution", "stop_reason", "unresolved_boundary_leaves", "unknown_volume_leaves")}

    geometry = evidence_result.get("review_geometry") if isinstance(evidence_result.get("review_geometry"), dict) else review_geometry(evidence_result)
    if geometry:
        receipt["evidence"] = geometry
        if receipt["kind"] == "operation":
            receipt["kind"] = "geometry_evidence"
    receipt.update(evidence_text(tool, evidence_result, receipt))
    if not running and not failed:
        edit = step_receipt.get("geometry_edit") if isinstance(step_receipt, dict) else None
        if isinstance(edit, dict) and edit.get("operation") in ("split_part", "detach_surface_region"):
            add_target(edit.get("new_entity_id"), edit.get("part_id"))
            contours = edit.get("seam_contours_world_m")
            if isinstance(contours, list):
                complete = [ring for ring in contours if isinstance(ring, list) and len(ring) >= 3
                            and all(vector(point, 3) for point in ring)]
                if complete:
                    receipt.update(kind="geometry_evidence",
                                   evidence={**receipt.get("evidence", {}), "polygons": complete})
        add_paired_search_summary(receipt, evidence_result)
        add_asset_observation(receipt, result)
        if decision := review_decision(result, args):
            receipt["decision"] = decision
    return receipt


class CallLog:
    def __init__(self, path):
        self.lock = Lock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("""CREATE TABLE IF NOT EXISTS calls(
            id INTEGER PRIMARY KEY, document TEXT NOT NULL, trace_id TEXT, status TEXT NOT NULL, body TEXT NOT NULL)""")
        self.db.execute("CREATE INDEX IF NOT EXISTS document_calls ON calls(document, id)")
        self.db.execute("CREATE INDEX IF NOT EXISTS trace_calls ON calls(document, trace_id, id)")
        self.db.execute("CREATE INDEX IF NOT EXISTS active_calls ON calls(status) WHERE status='running'")
        self.db.execute("""CREATE INDEX IF NOT EXISTS project_forks ON calls(document,trace_id)
            WHERE status='ok' AND json_extract(body,'$.tool')='branch_project'""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS call_event_chunks(
            call_id INTEGER NOT NULL, chunk INTEGER NOT NULL, events TEXT NOT NULL,
            PRIMARY KEY(call_id, chunk)) WITHOUT ROWID""")
        self.db.execute("""CREATE INDEX IF NOT EXISTS rotation_snapshots ON calls(
            document, json_extract(body,'$.result.branch'), json_extract(body,'$.result.step'), id)
            WHERE status='ok' AND json_extract(body,'$.tool')='motion-check-rotation'""")
        # A crash may leave a committed tool write without its final journal event.
        for row_id, body in self.db.execute("SELECT id,body FROM calls WHERE status='running'"):
            record = json.loads(body)
            record.update(status="failed", error_code="execution_interrupted",
                          error="Service restarted before the call outcome was recorded.")
            if "progress" in record:
                record["progress"]["capture_complete"] = False
            record["stages"].append({"name": "interrupted", "at": timestamp()})
            self.save(row_id, record)

    def close(self):
        self.db.close()

    def owns_working_copy(self, root, child, client_id, trace_ids):
        """Follow successful MCP forks from the bound project within this connection or solver run."""
        trace_params = ",".join("?" for _ in trace_ids)
        with self.lock:
            return self.db.execute(f"""WITH RECURSIVE owned(id) AS (
                VALUES (?)
                UNION
                SELECT json_extract(c.body,'$.result.document.id')
                  FROM calls c JOIN owned ON c.document=owned.id
                 WHERE c.status='ok' AND json_extract(c.body,'$.tool')='branch_project'
                   AND json_extract(c.body,'$.source')='mcp'
                   AND json_extract(c.body,'$.result.source.id')=c.document
                   AND (json_extract(c.body,'$.client_id')=? OR c.trace_id IN ({trace_params}))
            ) SELECT 1 FROM owned WHERE id=? LIMIT 1""",
                (root, client_id, *trace_ids, child)).fetchone() is not None

    def start(self, doc_id, request, source, trace_id, client_id):
        now = timestamp()
        call_id = request.get("call_id")
        message = request.get("source_message")
        record = dict(tool=summary(request["tool"]), source=source, trace_id=trace_id, client_id=client_id,
                      call_id=summary(call_id) if isinstance(call_id, str) else None,
                      source_message=summary(message) if isinstance(message, str) else None,
                      args=summary(request.get("args")), before=None, after=None, result=None,
                      status="running", error=None, error_code=None, duration_ms=None, started_at=now,
                      finished_at=None, stages=[{"name": "received", "at": now}])
        for field in ("activity_kind", "activity_group_id"):
            value = request.get(field)
            if isinstance(value, str) and value.strip() and len(value) <= 128:
                record[field] = value
        record["request"] = {k: summary(request[k]) for k in ("branch", "expected_revision", "tool_version")
                             if k in request}
        if isinstance(record["tool"], str):
            record["title"] = tool_title(record["tool"])
        try:
            with self.lock:
                row = self.db.execute("INSERT INTO calls(document,trace_id,status,body) VALUES(?,?,'running',?)",
                                      (doc_id, trace_id, json.dumps(record)))
            rotation_args = request.get("args") if request["tool"] == "motion-check-rotation" else None
            selections = request_cell_selections(request["tool"], request.get("args"))
            return Call(self, row.lastrowid, record, rotation_args, selections)
        except sqlite3.Error:
            logging.exception("Could not start tool call journal entry")
            return None

    def save(self, row_id, record, events=None, *, offset=0):
        try:
            with self.lock:
                # Publish each progress checkpoint or completed receipt atomically with its event suffix.
                with self.db:
                    if events:
                        self.db.execute("BEGIN")
                        self._append_event_chunks(row_id, events, offset)
                    self.db.execute("UPDATE calls SET status=?,body=? WHERE id=?",
                                    (record["status"], json.dumps(record), row_id))
        except sqlite3.Error:
            logging.exception("Could not update tool call journal entry %s", row_id)
            if events is not None:
                raise

    def _append_event_chunks(self, row_id, events, offset):
        index = 0
        while index < len(events):
            chunk, within = divmod(offset, EVENT_CHUNK_SIZE)
            row = self.db.execute("SELECT events FROM call_event_chunks WHERE call_id=? AND chunk=?",
                                  (row_id, chunk)).fetchone()
            existing = json.loads(row[0]) if row else []
            if len(existing) != within:
                raise sqlite3.IntegrityError("operation event chunks are not contiguous")
            take = min(EVENT_CHUNK_SIZE - within, len(events) - index)
            updated = [*existing, *events[index:index + take]]
            payload = json.dumps(updated, separators=(",", ":"))
            if row:
                self.db.execute("UPDATE call_event_chunks SET events=? WHERE call_id=? AND chunk=?",
                                (payload, row_id, chunk))
            else:
                self.db.execute("INSERT INTO call_event_chunks VALUES(?,?,?)", (row_id, chunk, payload))
            offset += take
            index += take

    def event_page(self, doc_id, row_id, offset, limit):
        with self.lock:
            row = self.db.execute("""SELECT COALESCE(json_extract(body,'$.visualization.operation_trace.event_count'),
                json_extract(body,'$.progress_event_count')), json_extract(body,'$.progress.metadata')
                FROM calls WHERE document=? AND id=?""", (doc_id, row_id)).fetchone()
            if row is None or row[0] is None:
                return None
            total = row[0]
            stop = min(offset + limit, total)
            rows = [] if offset >= stop else self.db.execute("""SELECT chunk,events FROM call_event_chunks
                WHERE call_id=? AND chunk BETWEEN ? AND ? ORDER BY chunk""",
                (row_id, offset // EVENT_CHUNK_SIZE, (stop - 1) // EVENT_CHUNK_SIZE)).fetchall()
        metadata = json.loads(row[1]) if row[1] else {}
        events = []
        for chunk, payload in rows:
            start = chunk * EVENT_CHUNK_SIZE
            page = json.loads(payload)[max(0, offset - start):stop - start]
            events.extend(_located_event(event, metadata) for event in page)
        return {"events": events, "offset": offset, "total": total, "next_offset": stop if stop < total else None}

    def page(self, doc_id, *, limit, order, boundary=None, trace_id=None, row_id=None):
        where = ["document=?"]
        args = [doc_id]
        if row_id is not None:
            where.append("id=?")
            args.append(row_id)
        if trace_id is not None:
            where.append("trace_id=?")
            args.append(trace_id)
        if boundary is not None:
            where.append("id>?" if order == "asc" else "id<?")
            args.append(boundary)
        direction = "ASC" if order == "asc" else "DESC"
        with self.lock:
            rows = self.db.execute(f"SELECT id,body FROM calls WHERE {' AND '.join(where)} "
                                   f"ORDER BY id {direction} LIMIT ?", (*args, limit + 1)).fetchall()
        calls = [{"id": key, **json.loads(body)} for key, body in rows[:limit]]
        for call in calls:
            if "visualization" not in call:
                call["visualization"] = visualization_receipt(
                    call.get("tool"), call.get("args"), call.get("result"), call.get("before"),
                    call_id=call["id"], failed=call.get("status") == "failed",
                    running=call.get("status") == "running")
                if snapshot := _progress_snapshot(call):
                    call["visualization"]["snapshot"] = snapshot
            elif call.get("status") == "ok" and isinstance(call["visualization"], dict):
                receipt = call["visualization"]
                if receipt.get("kind") == "octree_observation" and isinstance(receipt.get("cells"), list):
                    receipt["cells"] = [cell for cell in receipt["cells"] if _observation_cell(cell)]
                    total = (receipt.get("recursion") or {}).get("returned_nodes")
                    if type(total) is int:
                        receipt["omitted_cells"] = max(0, total - len(receipt["cells"]))
                add_paired_search_summary(receipt, call.get("result"))
                add_asset_observation(receipt, call.get("result"))
                if "decision" not in receipt and (decision := review_decision(call.get("result"), call.get("args"))):
                    receipt["decision"] = decision
        next_id = calls[-1]["id"] if len(rows) > limit else None
        return {"calls": calls, "next_before": next_id if order == "desc" else None,
                "next_after": next_id if order == "asc" else None}

    def evidence_summaries(self, doc_id, ids):
        """Read the cited receipts from this document's journal for a portable finding."""
        params = ",".join("?" for _ in ids)
        with self.lock:
            rows = self.db.execute(
                f"SELECT id,body FROM calls WHERE document=? AND id IN ({params})", (doc_id, *ids)).fetchall()
        summaries = {}
        for row_id, body in rows:
            call = json.loads(body)
            summaries[str(row_id)] = {k: call.get(k) for k in ("tool", "status", "started_at", "after")}
        return summaries

    def latest_rotation(self, doc_id, branch, step):
        # Historical viewers used to record their own replays as browser calls.
        # Only actual tool requests should replace the motion shown at this snapshot.
        with self.lock:
            row = self.db.execute("""SELECT id, body FROM calls WHERE document=? AND status='ok'
                AND json_extract(body,'$.tool')='motion-check-rotation'
                AND json_extract(body,'$.result.branch')=? AND json_extract(body,'$.result.step')=?
                AND NOT (json_extract(body,'$.source')='browser'
                         AND COALESCE(json_extract(body,'$.source_message'),'') LIKE '重放工作台转动查询 #%')
                ORDER BY id DESC LIMIT 1""", (doc_id, branch, step)).fetchone()
        return {"calls": [{"id": row[0], **json.loads(row[1])}] if row else []}


class Call:
    def __init__(self, journal, row_id, record, rotation_args=None, selections=None):
        self.journal = journal
        self.row_id = row_id
        self.record = record
        self.rotation_args = rotation_args
        self.request_selections = selections or []
        self.started = monotonic()
        self.keyframes = EventKeyframes()

    def stage(self, name, *, before=None, handler=None):
        stage = {"name": name, "at": timestamp()}
        if handler:
            stage["handler"] = handler
        if before is not None:
            self.record["before"] = cursor(before)
        if name == "receipt":
            # A receipt can predate the current branch and revision.
            self.record["after"] = self.record["before"]
        self.record["stages"].append(stage)
        self.journal.save(self.row_id, self.record)

    def progress(self, payload):
        if not isinstance(payload, dict):
            return
        metadata = payload.get("metadata")
        event = payload.get("event")
        if not isinstance(metadata, dict) or not isinstance(event, dict):
            return
        batch = payload.get("batch", [event])
        observed = payload["event_count"]
        offset = self.record.get("progress_event_count", 0)
        targets = metadata.get("targets") if isinstance(metadata.get("targets"), list) else []
        normalized_event = {**event, "targets": _event_references(event, targets)}
        normalized_batch = [{**item, "targets": _event_references(item, targets)}
                            for item in batch if isinstance(item, dict)]
        # Preserve a contiguous prefix after a failed write. A final retained trace
        # can recover the missing suffix, while a streamed-only query exposes the gap.
        if observed - len(normalized_batch) != offset:
            batch = []
        else:
            batch = normalized_batch
        progress = {"kind": "operation", "metadata": metadata, "event_count": observed,
                    "event": _located_event(normalized_event, metadata), "updated_at": timestamp()}
        lost = max(self.record.get("progress_lost_events", 0), observed - offset - len(batch))
        record = {**self.record, "progress": progress, "progress_event_count": offset + len(batch),
                  "progress_lost_events": lost}
        keyframes = self.keyframes.with_batch(batch, offset)
        record["event_keyframes"] = keyframes.positions
        try:
            self.journal.save(self.row_id, record, batch, offset=offset)
        except sqlite3.Error:
            record["progress_event_count"] = offset
            record["progress_lost_events"] = max(record["progress_lost_events"], observed - offset)
            record["event_keyframes"] = self.keyframes.positions
        else:
            self.keyframes = keyframes
        self.record = record

    def finish(self, response, http_status):
        now = timestamp()
        ok = response.get("status") == "ok" and http_status < 400
        if self.record["after"] is None and isinstance(response.get("state"), dict):
            self.record["after"] = cursor(response["state"])
        # Capture the actual geometry path before the journal truncates large
        # result payloads. Write tools return their edit receipt inside the step.
        result = response.get("result")
        if ok and self.rotation_args is not None:
            # The tool has validated this bounded set of at most 16 members per
            # side. Retain all member IDs even when a generic preview truncates.
            self.record["args"] = self.rotation_args
        if ok and isinstance(result, dict):
            receipt = result.get("step")
            evidence = receipt.get("geometry_edit", {}) if isinstance(receipt, dict) else result
            if isinstance(evidence, dict) and evidence.get("search_method") in (
                "octree", "direct", "mixed", "source_bvh_axis"
            ):
                self.record["search_method"] = evidence["search_method"]
        events = None
        metadata = None
        trace = result.get("operation_trace") if isinstance(result, dict) else None
        event_offset = self.record.get("progress_event_count", 0)
        if ok and isinstance(trace, dict) and isinstance(trace.get("events"), list):
            events = trace["events"]
            metadata = {key: value for key, value in trace.items() if key != "events"}
            metadata.update(event_count=len(events), call_id=self.row_id)
            result = {key: value for key, value in result.items() if key != "operation_trace"}
            response = {**response, "result": {**result, "operation_trace": metadata}}
        # The replay consumes the full rings. Keep the tool response and its preview
        # at their original size, including for retried calls served from history.
        tool_result = result
        edit_step = result.get("step") if isinstance(result, dict) else None
        edit = edit_step.get("geometry_edit") if isinstance(edit_step, dict) else None
        if isinstance(edit, dict) and "seam_contours_world_m" in edit:
            compact_edit = {key: value for key, value in edit.items() if key != "seam_contours_world_m"}
            tool_result = {**result, "step": {**edit_step, "geometry_edit": compact_edit}}
            response = {**response, "result": tool_result}
        if (self.record.get("tool") == "analyze_geometry_components"
                and isinstance(tool_result, dict) and "next_face_call" in tool_result):
            # Keep the same face and triangle samples under the journal's preview budget.
            preview_input = dict(tool_result)
            continuation = preview_input.pop("next_face_call")
            result_preview = summary(preview_input, result_preview=True)
            result_preview["next_face_call"] = summary(continuation)
        else:
            result_preview = summary(tool_result, result_preview=True)
        if ok and self.record["tool"] == "geometry-query-spatial":
            result_preview.update(_spatial_scopes(tool_result["operations"]))
        if ok and self.record.get("tool") == "project-save-finding" and isinstance(tool_result, dict):
            # Session validates this bounded list. Keep the links even when a long details table is shortened.
            if isinstance(tool_result.get("evidence_call_ids"), list):
                result_preview["evidence_call_ids"] = tool_result["evidence_call_ids"]
        if (ok and self.record.get("tool") == "geometry-split-part" and isinstance(edit, dict)
                and "stored_mesh_checks" in edit):
            # The general journal preview can truncate the step's nested face lineage.
            result_preview["stored_mesh_checks"] = edit["stored_mesh_checks"]
        if (ok and self.record.get("tool") == "geometry-locate-bounds" and isinstance(tool_result, dict)
                and "comparison_snapshot" in tool_result):
            result_preview["comparison_snapshot"] = tool_result["comparison_snapshot"]
        geometry = review_geometry(result)
        if isinstance(result_preview, dict) and geometry:
            result_preview["review_geometry"] = geometry
        position = self.record.get("before")
        if ok and isinstance(result, dict) and isinstance(result.get("step"), dict):
            if result["step"].get("tool") == self.record.get("tool") and not any(
                    stage["name"] == "receipt" for stage in self.record["stages"]):
                position = self.record.get("after") or position
        visualization = visualization_receipt(self.record.get("tool"), self.record.get("args"), result,
                                               position, call_id=self.row_id,
                                               failed=not ok, operation_trace=metadata)
        if ok:
            selections = self.request_selections.copy()
            if returned := result_cell_selection(self.record["tool"], result):
                selections.append(returned)
            if selections:
                visualization["cell_selections"] = selections
        event_count = len(events) if events is not None else event_offset
        if self.record.get("progress"):
            self.record["progress"]["capture_complete"] = bool(ok and
                (events is not None or self.record.get("progress_lost_events", 0) == 0))
        final_record = dict(self.record, status="ok" if ok else "failed", http_status=http_status,
                            error=summary(response.get("error")), error_code=summary(response.get("error_code")),
                            result=result_preview, visualization=visualization, finished_at=now,
                            duration_ms=round((monotonic() - self.started) * 1000, 2),
                            stages=[*self.record["stages"], {"name": "reply" if ok else "failed", "at": now}])
        if events is not None or "progress" in self.record:
            final_record["progress_event_count"] = event_count
        suffix = events[event_offset:] if events is not None else None
        if events is not None and "progress" in final_record:
            final_record["progress_lost_events"] = max(0, self.record["progress"]["event_count"] - event_count)
        if suffix:
            final_record["event_keyframes"] = self.keyframes.with_batch(suffix, event_offset).positions
        self.journal.save(self.row_id, final_record, suffix, offset=event_offset)
        self.record = final_record
        return response
