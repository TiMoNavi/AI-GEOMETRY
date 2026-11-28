"""Durable, project-scoped chat records and world-analysis defaults."""

from __future__ import annotations

from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3
from threading import Lock
from time import time


DEFAULT_PROJECT_SETTINGS = {
    "import_voxel_size_m": 0.1,
    "minimum_cell_size_m": 0.001,
}


class AgentStore:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._lock = Lock()
        with closing(self._connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS agent_sessions (
                    document_id TEXT PRIMARY KEY,
                    thread_id TEXT,
                    status TEXT NOT NULL DEFAULT 'idle',
                    error TEXT,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS agent_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    document_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    content TEXT NOT NULL,
                    trace_id TEXT,
                    activity_item_id TEXT,
                    progress_item_id TEXT,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS agent_events_by_document
                    ON agent_events(document_id, id);
                CREATE TABLE IF NOT EXISTS agent_turns (
                    document_id TEXT NOT NULL,
                    trace_id TEXT NOT NULL,
                    codex_thread_id TEXT,
                    started_at REAL NOT NULL,
                    completed_at REAL,
                    status TEXT NOT NULL,
                    duration_ms INTEGER,
                    model TEXT,
                    reasoning_effort TEXT,
                    token_usage_json TEXT,
                    cumulative_usage_json TEXT,
                    error TEXT,
                    exit_code INTEGER,
                    PRIMARY KEY(document_id, trace_id)
                );
                CREATE INDEX IF NOT EXISTS agent_turns_by_document
                    ON agent_turns(document_id, started_at);
                CREATE TABLE IF NOT EXISTS agent_turn_usage_samples (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    document_id TEXT NOT NULL,
                    trace_id TEXT NOT NULL,
                    sample_index INTEGER NOT NULL,
                    model TEXT NOT NULL,
                    request_usage_json TEXT,
                    cumulative_usage_json TEXT,
                    created_at REAL NOT NULL,
                    UNIQUE(document_id, trace_id, sample_index)
                );
                CREATE INDEX IF NOT EXISTS agent_usage_by_turn
                    ON agent_turn_usage_samples(document_id, trace_id, sample_index);
                CREATE TABLE IF NOT EXISTS agent_project_settings (
                    document_id TEXT PRIMARY KEY,
                    settings_json TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );
            """)
            db.execute("BEGIN IMMEDIATE")
            columns = {row[1] for row in db.execute("PRAGMA table_info(agent_events)")}
            if "trace_id" not in columns:
                db.execute("ALTER TABLE agent_events ADD COLUMN trace_id TEXT")
            if "activity_item_id" not in columns:
                db.execute("ALTER TABLE agent_events ADD COLUMN activity_item_id TEXT")
            if "progress_item_id" not in columns:
                db.execute("ALTER TABLE agent_events ADD COLUMN progress_item_id TEXT")
            db.execute(
                "CREATE INDEX IF NOT EXISTS agent_events_by_activity "
                "ON agent_events(document_id, trace_id, activity_item_id) "
                "WHERE activity_item_id IS NOT NULL"
            )
            db.commit()

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        return db

    def ensure(self, document_id: str):
        with self._lock, closing(self._connect()) as db:
            db.execute("INSERT OR IGNORE INTO agent_sessions(document_id, updated_at) VALUES(?, ?)",
                       (document_id, time()))
            db.execute("INSERT OR IGNORE INTO agent_project_settings(document_id, settings_json, updated_at) "
                       "VALUES(?, ?, ?)", (document_id, json.dumps(DEFAULT_PROJECT_SETTINGS), time()))
            db.commit()

    def replay_notes(self, document_id: str, trace_ids: tuple[str, ...] = (), *, after: int = 0, limit: int = 200):
        if isinstance(trace_ids, str):
            trace_ids = (trace_ids,)
        with closing(self._connect()) as db:
            db.execute("BEGIN")
            sql = """SELECT id, role, event_type, content, trace_id, created_at FROM agent_events
                     WHERE document_id = ? AND trace_id IS NOT NULL AND role IN ('user', 'assistant')
                     AND event_type IN ('message', 'progress')"""
            params = (document_id,)
            if trace_ids:
                sql += " AND trace_id IN (" + ",".join("?" for _ in trace_ids) + ")"
                params += trace_ids
            sql += " AND id > ?"
            params += (after,)
            events = db.execute(sql + " ORDER BY id LIMIT ?", (*params, limit + 1)).fetchall()
            turns = []
            if trace_ids:
                turns = db.execute(
                    "SELECT trace_id, status FROM agent_turns WHERE document_id = ? AND trace_id IN (" +
                    ",".join("?" for _ in trace_ids) + ") ORDER BY started_at",
                    (document_id, *trace_ids),
                ).fetchall()
        has_more = len(events) > limit
        events = events[:limit]
        return {"events": [dict(event) for event in events],
                "next_after": events[-1]["id"] if has_more and events else None,
                "turns": [dict(turn) for turn in turns]}

    def session(self, document_id: str):
        self.ensure(document_id)
        with closing(self._connect()) as db:
            row = db.execute("SELECT * FROM agent_sessions WHERE document_id = ?", (document_id,)).fetchone()
            events = db.execute("SELECT role, event_type, content, trace_id, activity_item_id, "
                                "progress_item_id, created_at FROM agent_events "
                                "WHERE document_id = ? ORDER BY id DESC LIMIT 1000", (document_id,)).fetchall()
            turn_rows = db.execute(
                "SELECT * FROM agent_turns WHERE document_id = ? ORDER BY started_at DESC LIMIT 100",
                (document_id,),
            ).fetchall()
            turns = [dict(turn) for turn in reversed(turn_rows)]
            trace_ids = [turn["trace_id"] for turn in turns]
            samples_by_trace = {trace_id: [] for trace_id in trace_ids}
            if trace_ids:
                placeholders = ",".join("?" for _ in trace_ids)
                sample_rows = db.execute(
                    "SELECT trace_id, sample_index, model, request_usage_json, cumulative_usage_json, created_at "
                    "FROM agent_turn_usage_samples WHERE document_id = ? AND trace_id IN (" + placeholders + ") "
                    "ORDER BY trace_id, sample_index",
                    (document_id, *trace_ids),
                ).fetchall()
                for sample in sample_rows:
                    samples_by_trace[sample["trace_id"]].append({
                        "sample_index": sample["sample_index"],
                        "model": sample["model"],
                        "last_token_usage": json.loads(sample["request_usage_json"])
                        if sample["request_usage_json"] else None,
                        "total_token_usage": json.loads(sample["cumulative_usage_json"])
                        if sample["cumulative_usage_json"] else None,
                        "created_at": sample["created_at"],
                    })
            for turn in turns:
                usage = json.loads(turn["token_usage_json"]) if turn["token_usage_json"] else None
                turn["token_usage"] = None
                if usage and usage["by_model"]:
                    turn["token_usage"] = {
                        **usage["totals"],
                        "source": "sum_last_token_usage",
                        "by_model": usage["by_model"],
                    }
                turn["total_token_usage"] = (
                    json.loads(turn["cumulative_usage_json"]) if turn["cumulative_usage_json"] else None
                )
                turn["finished_at"] = turn["completed_at"]
                turn["usage_samples"] = samples_by_trace[turn["trace_id"]]
                turn.pop("token_usage_json")
                turn.pop("cumulative_usage_json")
        return {"thread_id": row["thread_id"], "status": row["status"], "error": row["error"],
                "events": [dict(event) for event in reversed(events)], "turns": turns}

    def mark_interrupted_sessions(self):
        message = "工作台重启时本轮尚未完成，可以继续发送任务。"
        with self._lock, closing(self._connect()) as db:
            interrupted = db.execute("SELECT document_id FROM agent_sessions WHERE status = 'running'").fetchall()
            if interrupted:
                completed = time()
                db.execute(
                    "UPDATE agent_turns SET status = 'interrupted', completed_at = ?, "
                    "duration_ms = MAX(0, CAST((? - started_at) * 1000 AS INTEGER)), "
                    "error = COALESCE(error, ?) WHERE status = 'running' AND document_id IN "
                    "(SELECT document_id FROM agent_sessions WHERE status = 'running')",
                    (completed, completed, message),
                )
                db.execute("UPDATE agent_sessions SET status = 'failed', error = ?, updated_at = ? "
                           "WHERE status = 'running'", (message, time()))
                db.executemany("INSERT INTO agent_events(document_id, role, event_type, content, created_at) "
                               "VALUES(?, 'system', 'interrupted', ?, ?)",
                               [(row["document_id"], message, time()) for row in interrupted])
                db.commit()

    def set_status(self, document_id: str, status: str, error: str | None = None):
        with self._lock, closing(self._connect()) as db:
            db.execute("UPDATE agent_sessions SET status = ?, error = ?, updated_at = ? WHERE document_id = ?",
                       (status, error, time(), document_id))
            db.commit()

    def set_thread_id(self, document_id: str, thread_id: str):
        with self._lock, closing(self._connect()) as db:
            db.execute("UPDATE agent_sessions SET thread_id = ?, updated_at = ? WHERE document_id = ?",
                       (thread_id, time(), document_id))
            db.commit()

    def start_turn(self, document_id: str, trace_id: str, *, model: str, reasoning_effort: str):
        started = time()
        self.ensure(document_id)
        with self._lock, closing(self._connect()) as db:
            db.execute(
                "INSERT INTO agent_turns(document_id, trace_id, started_at, status, model, reasoning_effort) "
                "VALUES(?, ?, ?, 'running', ?, ?) ON CONFLICT(document_id, trace_id) DO NOTHING",
                (document_id, trace_id, started, model, reasoning_effort),
            )
            db.commit()
        return started

    def set_turn_thread_id(self, document_id: str, trace_id: str, thread_id: str):
        with self._lock, closing(self._connect()) as db:
            db.execute(
                "UPDATE agent_turns SET codex_thread_id = ? WHERE document_id = ? AND trace_id = ?",
                (thread_id, document_id, trace_id),
            )
            db.commit()

    def add_turn_usage_sample(self, document_id: str, trace_id: str, sample_index: int, model: str,
                              request_usage: dict | None, cumulative_usage: dict | None):
        created_at = time()
        request_json = json.dumps(request_usage, allow_nan=False) if request_usage is not None else None
        cumulative_json = json.dumps(cumulative_usage, allow_nan=False) if cumulative_usage is not None else None
        with self._lock, closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "INSERT OR IGNORE INTO agent_turn_usage_samples "
                "(document_id, trace_id, sample_index, model, request_usage_json, cumulative_usage_json, created_at) "
                "VALUES(?, ?, ?, ?, ?, ?, ?)",
                (document_id, trace_id, sample_index, model, request_json, cumulative_json, created_at),
            )
            rows = db.execute(
                "SELECT model, request_usage_json FROM agent_turn_usage_samples "
                "WHERE document_id = ? AND trace_id = ? ORDER BY sample_index",
                (document_id, trace_id),
            ).fetchall()
            by_model = {}
            for row in rows:
                usage = json.loads(row["request_usage_json"]) if row["request_usage_json"] else None
                if usage is None:
                    continue
                totals = by_model.setdefault(row["model"], {})
                for key, value in usage.items():
                    totals[key] = totals.get(key, 0) + value
            summary = {"by_model": by_model, "totals": {}}
            for totals in by_model.values():
                for key, value in totals.items():
                    summary["totals"][key] = summary["totals"].get(key, 0) + value
            db.execute(
                "UPDATE agent_turns SET token_usage_json = ?, "
                "cumulative_usage_json = COALESCE(?, cumulative_usage_json) "
                "WHERE document_id = ? AND trace_id = ?",
                (json.dumps(summary, allow_nan=False), cumulative_json, document_id, trace_id),
            )
            db.commit()
        return summary

    def finish_turn(self, document_id: str, trace_id: str, *, status: str, duration_ms: int,
                    error: str | None = None, exit_code: int | None = None):
        completed = time()
        allowed = {"completed", "failed", "cancelled", "interrupted"}
        if status not in allowed:
            raise ValueError(f"invalid agent turn status: {status}")
        with self._lock, closing(self._connect()) as db:
            db.execute(
                "UPDATE agent_turns SET status = ?, completed_at = ?, duration_ms = ?, error = ?, exit_code = ? "
                "WHERE document_id = ? AND trace_id = ?",
                (status, completed, max(0, duration_ms), error, exit_code, document_id, trace_id),
            )
            db.commit()

    def add_event(self, document_id: str, role: str, event_type: str, content: str,
                  trace_id: str | None = None):
        with self._lock, closing(self._connect()) as db:
            db.execute("INSERT INTO agent_events(document_id, role, event_type, content, trace_id, created_at) "
                       "VALUES(?, ?, ?, ?, ?, ?)", (document_id, role, event_type, content, trace_id, time()))
            db.commit()

    def upsert_activity(self, document_id: str, content: str, trace_id: str, item_id: str):
        with self._lock, closing(self._connect()) as db:
            updated = db.execute(
                "UPDATE agent_events SET content = ? WHERE document_id = ? AND trace_id = ? "
                "AND activity_item_id = ? AND event_type = 'activity'",
                (content, document_id, trace_id, item_id),
            )
            if updated.rowcount == 0:
                db.execute(
                    "INSERT INTO agent_events(document_id, role, event_type, content, trace_id, "
                    "activity_item_id, created_at) VALUES(?, 'assistant', 'activity', ?, ?, ?, ?)",
                    (document_id, content, trace_id, item_id, time()),
                )
            db.commit()

    def upsert_progress(self, document_id: str, content: str, trace_id: str, item_id: str):
        with self._lock, closing(self._connect()) as db:
            updated = db.execute(
                "UPDATE agent_events SET content = ? WHERE document_id = ? AND trace_id = ? "
                "AND progress_item_id = ? AND event_type = 'progress'",
                (content, document_id, trace_id, item_id),
            )
            if updated.rowcount == 0:
                db.execute(
                    "INSERT INTO agent_events(document_id, role, event_type, content, trace_id, "
                    "progress_item_id, created_at) VALUES(?, 'assistant', 'progress', ?, ?, ?, ?)",
                    (document_id, content, trace_id, item_id, time()),
                )
            db.commit()

    def project_settings(self, document_id: str):
        self.ensure(document_id)
        with closing(self._connect()) as db:
            row = db.execute("SELECT settings_json FROM agent_project_settings WHERE document_id = ?",
                             (document_id,)).fetchone()
        stored = json.loads(row["settings_json"])
        return {key: stored.get(key, default) for key, default in DEFAULT_PROJECT_SETTINGS.items()}

    def update_project_settings(self, document_id: str, settings: dict):
        if not isinstance(settings, dict) or set(settings) != set(DEFAULT_PROJECT_SETTINGS):
            raise ValueError("工程参数只支持导入格宽和最小计算格宽")
        if any(isinstance(value, bool) or not isinstance(value, (int, float))
               for value in settings.values()):
            raise ValueError("工程参数必须是有限数值")
        values = {key: float(settings[key]) for key in DEFAULT_PROJECT_SETTINGS}
        if any(not math.isfinite(value) for value in values.values()):
            raise ValueError("工程参数必须是有限数值")
        if not 1e-6 <= values["import_voxel_size_m"] <= 10:
            raise ValueError("导入格宽应在 0.000001–10 米之间")
        if not 1e-6 <= values["minimum_cell_size_m"] <= values["import_voxel_size_m"]:
            raise ValueError("最小计算格宽应不大于导入格宽，且至少为 0.000001 米")
        self.ensure(document_id)
        with self._lock, closing(self._connect()) as db:
            db.execute("UPDATE agent_project_settings SET settings_json = ?, updated_at = ? WHERE document_id = ?",
                       (json.dumps(values), time(), document_id))
            db.commit()
        return values

    def close(self):
        return None
