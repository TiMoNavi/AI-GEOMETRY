"""Workspace-local execution journal, independent of editable world history."""

from datetime import datetime, timezone
from itertools import islice
import json
import logging
import sqlite3
from threading import Lock
from time import monotonic

from .tools import tool_title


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


def cursor(state):
    if state is None:
        return None
    return {key: state[key] for key in ("branch", "head", "tip", "revision", "world_version")}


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
        self.db.execute("""CREATE INDEX IF NOT EXISTS rotation_snapshots ON calls(
            document, json_extract(body,'$.result.branch'), json_extract(body,'$.result.step'), id)
            WHERE status='ok' AND json_extract(body,'$.tool')='motion-check-rotation'""")
        # A crash may leave a committed tool write without its final journal event.
        for row_id, body in self.db.execute("SELECT id,body FROM calls WHERE status='running'"):
            record = json.loads(body)
            record.update(status="failed", error_code="execution_interrupted",
                          error="Service restarted before the call outcome was recorded.")
            record["stages"].append({"name": "interrupted", "at": timestamp()})
            self.save(row_id, record)

    def close(self):
        self.db.close()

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
        record["request"] = {k: summary(request[k]) for k in ("branch", "expected_revision", "tool_version")
                             if k in request}
        if isinstance(record["tool"], str):
            record["title"] = tool_title(record["tool"])
        try:
            with self.lock:
                row = self.db.execute("INSERT INTO calls(document,trace_id,status,body) VALUES(?,?,'running',?)",
                                      (doc_id, trace_id, json.dumps(record)))
            rotation_args = request.get("args") if request["tool"] == "motion-check-rotation" else None
            return Call(self, row.lastrowid, record, rotation_args)
        except sqlite3.Error:
            logging.exception("Could not start tool call journal entry")
            return None

    def save(self, row_id, record):
        try:
            with self.lock:
                self.db.execute("UPDATE calls SET status=?,body=? WHERE id=?",
                                (record["status"], json.dumps(record), row_id))
        except sqlite3.Error:
            logging.exception("Could not update tool call journal entry %s", row_id)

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
        next_id = calls[-1]["id"] if len(rows) > limit else None
        return {"calls": calls, "next_before": next_id if order == "desc" else None,
                "next_after": next_id if order == "asc" else None}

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
    def __init__(self, journal, row_id, record, rotation_args=None):
        self.journal = journal
        self.row_id = row_id
        self.record = record
        self.rotation_args = rotation_args
        self.started = monotonic()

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
            if isinstance(evidence, dict) and evidence.get("search_method") in ("octree", "direct", "mixed"):
                self.record["search_method"] = evidence["search_method"]
        self.record.update(status="ok" if ok else "failed", http_status=http_status,
                           error=summary(response.get("error")), error_code=summary(response.get("error_code")),
                           result=summary(response.get("result"), result_preview=True), finished_at=now,
                           duration_ms=round((monotonic() - self.started) * 1000, 2))
        self.record["stages"].append({"name": "reply" if ok else "failed", "at": now})
        self.journal.save(self.row_id, self.record)
