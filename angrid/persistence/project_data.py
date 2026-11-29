"""Portable task materials and geometry settings owned by one project database."""

from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3
from time import time


DEFAULT_PROJECT_SETTINGS = {"import_voxel_size_m": 0.1, "minimum_cell_size_m": 0.001}
MAX_ATTACHMENT_BYTES = 32 * 1024 * 1024
IMAGE_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}


BRIEF_FIELDS = ("tasks", "constraints", "inputs", "unknowns", "deliverables", "steps")


def validate_brief(brief):
    if not isinstance(brief, dict) or set(brief) != set(BRIEF_FIELDS):
        raise ValueError("拆题清单字段不完整")
    for key in BRIEF_FIELDS:
        items = brief[key]
        if not isinstance(items, list) or any(not isinstance(item, str) or not item.strip() for item in items):
            raise ValueError(f"拆题清单字段 {key} 需要非空文本条目")
    if not brief["tasks"] or not brief["steps"]:
        raise ValueError("拆题清单缺少任务或执行步骤")
    return brief


def create_tables(db):
    db.execute("""CREATE TABLE IF NOT EXISTS project_geometry_settings (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), body TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS project_task (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), body TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS project_attachments (
        file TEXT PRIMARY KEY, data BLOB NOT NULL)""")


def validated_settings(settings):
    if not isinstance(settings, dict) or set(settings) != set(DEFAULT_PROJECT_SETTINGS):
        raise ValueError("工程参数只支持导入格宽和最小计算格宽")
    if any(type(value) not in (int, float) or (type(value) is float and not math.isfinite(value))
           for value in settings.values()):
        raise ValueError("工程参数必须是有限数值")
    if not 1e-6 <= settings["import_voxel_size_m"] <= 10:
        raise ValueError("导入格宽应在 0.000001–10 米之间")
    if not 1e-6 <= settings["minimum_cell_size_m"] <= settings["import_voxel_size_m"]:
        raise ValueError("最小计算格宽应不大于导入格宽，且至少为 0.000001 米")
    return {key: float(settings[key]) for key in DEFAULT_PROJECT_SETTINGS}


def read_project_settings(db, *, default_if_missing=True):
    row = db.execute("SELECT body FROM project_geometry_settings WHERE singleton=1").fetchone()
    if row is None:
        return DEFAULT_PROJECT_SETTINGS.copy() if default_if_missing else None
    return validated_settings(json.loads(row[0]))


def write_project_settings(db, settings):
    values = validated_settings(settings)
    db.execute("INSERT OR REPLACE INTO project_geometry_settings VALUES(1,?)", (json.dumps(values),))
    return values


def read_task(db):
    row = db.execute("SELECT body FROM project_task WHERE singleton=1").fetchone()
    if not row:
        return {"status": "none"}
    state = json.loads(row[0])
    if not isinstance(state, dict):
        raise ValueError("工程拆题记录无效")
    state.setdefault("brief_version", 1)
    state.setdefault("brief_history", [])
    state.setdefault("clarifications", [])
    return state


def effective_constraints(state):
    notes = state["clarifications"]
    if not notes:
        return state["task_constraints"]
    sections = [state["task_constraints"], "按版本顺序应用以下用户澄清；同一要求以较新澄清为准。"]
    sections.extend(f"第{item['version']}版：{item['text']}" for item in notes)
    return "\n".join(section for section in sections if section)


def save_task(db, state):
    db.execute("INSERT OR REPLACE INTO project_task VALUES(1,?)", (json.dumps(state, ensure_ascii=False),))


def create_task(db, statement, constraints, attachments, prior_thread_id=None, *, solution_guidance=""):
    if read_task(db)["status"] != "none":
        raise ValueError("当前工程已保存原题，请查看已有拆题清单")
    state = {"status": "pending", "task_statement": statement, "task_constraints": constraints,
             "created_at": time(), "prior_thread_id": prior_thread_id, "brief": None, "error": None,
             "attachments": [meta for meta, _ in attachments],
             "brief_version": 1, "brief_history": [], "clarifications": []}
    if solution_guidance:
        state["solution_guidance"] = solution_guidance
    save_task(db, state)
    db.executemany("INSERT INTO project_attachments VALUES(?,?)",
                   [(meta["file"], data) for meta, data in attachments])


def _attachment_files(state):
    metas = state.get("attachments")
    if not isinstance(metas, list):
        raise ValueError("工程附件列表无效")
    names = set()
    for index, meta in enumerate(metas):
        name = meta["name"]
        if (not isinstance(name, str) or not 0 < len(name) <= 255 or not name.isprintable()
                or any(c in name for c in "/\\:") or name.casefold() in names):
            raise ValueError("工程附件名称无效")
        ext = Path(name).suffix.lower()
        if meta["file"] != f"{index}{ext}" or ext not in {".glb", *IMAGE_MIME}:
            raise ValueError("工程附件文件名无效")
        if ext == ".glb":
            if not isinstance(meta.get("summary"), dict) or "mime" in meta:
                raise ValueError("工程模型摘要无效")
        elif meta.get("mime") != IMAGE_MIME[ext] or "summary" in meta:
            raise ValueError("工程图片类型无效")
        names.add(name.casefold())
        yield meta["file"]


def validate_project_data(db):
    read_project_settings(db)
    files = set()
    attachments = []
    row = db.execute("SELECT body FROM project_task WHERE singleton=1").fetchone()
    if row:
        state = read_task(db)
        if (not isinstance(state, dict) or state["status"] not in {"pending", "running", "failed", "ready"}
                or not isinstance(state["task_statement"], str) or not state["task_statement"].strip()
                or len(state["task_statement"]) > 20000
                or not isinstance(state["task_constraints"], str) or len(state["task_constraints"]) > 20000
                or not isinstance(state.get("solution_guidance", ""), str) or len(state.get("solution_guidance", "")) > 20000
                or (state.get("error") is not None and not isinstance(state["error"], str))):
            raise ValueError("工程题面或拆题状态无效")
        if state["status"] == "ready":
            validate_brief(state["brief"])
        version = state["brief_version"]
        history = state["brief_history"]
        if (type(version) is not int or version < 1 or not isinstance(history, list)
                or len(history) != version - 1):
            raise ValueError("拆题版本或历史无效")
        for index, entry in enumerate(history, 1):
            if (not isinstance(entry, dict) or type(entry.get("brief_version")) is not int
                    or entry["brief_version"] != index or entry.get("status") not in ("ready", "failed")):
                raise ValueError("拆题历史版本无效")
            if entry["status"] == "ready":
                validate_brief(entry.get("brief"))
        if not isinstance(state["clarifications"], list):
            raise ValueError("题面澄清列表无效")
        last_version = 1
        for note in state["clarifications"]:
            if (not isinstance(note, dict) or type(note.get("version")) is not int
                    or not last_version < note["version"] <= version or not isinstance(note.get("text"), str)
                    or not note["text"].strip() or len(note["text"]) > 20000):
                raise ValueError("题面澄清无效")
            last_version = note["version"]
        files = set(_attachment_files(state))
        attachments = state["attachments"]
    rows = db.execute("SELECT file,length(data),typeof(data) FROM project_attachments").fetchall()
    if (files != {row[0] for row in rows} or any(row[2] != "blob" or not row[1] for row in rows)
            or sum(row[1] for row in rows) > MAX_ATTACHMENT_BYTES):
        raise ValueError("工程附件内容缺失或超出大小限制")
    if attachments:
        from ..importers.task_attachments import inspect_attachment

        for meta in attachments:
            data, = db.execute("SELECT data FROM project_attachments WHERE file=?", (meta["file"],)).fetchone()
            # Rebuild model summaries using the same input as a fresh upload.
            meta.update(inspect_attachment(meta["name"], data))
        save_task(db, state)


def migrate_workspace_data(store, directory, doc_id):
    """Import the old workspace sidecars once, only for this project's local identity."""
    db = store.db
    if db.execute("SELECT 1 FROM project_geometry_settings").fetchone():
        return
    materials = directory / "task-briefs" / doc_id
    state_file = materials / "state.json"
    settings = DEFAULT_PROJECT_SETTINGS.copy()
    old_store = directory / "agent-workspaces" / doc_id / "agent.sqlite3"
    if old_store.is_file():
        with closing(sqlite3.connect(old_store.as_uri() + "?mode=ro", uri=True)) as agent:
            if agent.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='agent_project_settings'").fetchone():
                row = agent.execute("SELECT settings_json FROM agent_project_settings WHERE document_id=?", (doc_id,)).fetchone()
                if row:
                    settings.update(json.loads(row[0]))
    with store.atomic():
        if state_file.is_file() and read_task(db)["status"] == "none":
            state = json.loads(state_file.read_text(encoding="utf-8"))
            for file in _attachment_files(state):
                db.execute("INSERT INTO project_attachments VALUES(?,?)", (file, (materials / file).read_bytes()))
            save_task(db, state)
            validate_project_data(db)
        write_project_settings(db, settings)


def detach_workspace_state(db):
    """A copied document has its own planner worker and Codex session."""
    state = read_task(db)
    if state["status"] != "none":
        state["prior_thread_id"] = None
        if state["status"] in {"pending", "running"}:
            state.update(status="failed", error="拆题尚未完成，可从原材料重试。")
        save_task(db, state)
    write_project_settings(db, read_project_settings(db))
