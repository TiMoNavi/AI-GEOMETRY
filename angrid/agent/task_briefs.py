"""Project-local task materials and the independent planning turn."""

import base64
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
from time import time

from .config import load_config
from .planner import run_task_planner
from .planning_scene import prepare_planning_scene
from ..persistence.project_data import BRIEF_FIELDS, create_task, effective_constraints, read_project_settings, read_task, save_task


class BriefConflict(ValueError):
    """The client must refresh or wait for the active turn before changing the brief."""


class TaskBriefs:
    def __init__(self, documents, config_path):
        self.documents = documents
        self.material_cache = TemporaryDirectory(prefix="angrid-materials-")
        self.config_path = config_path
        self.lock = Lock()
        self.workers = {}
        self.closing = Event()

    @contextmanager
    def _store(self, doc_id):
        with self.documents.use(doc_id) as session, session.locked_store() as store:
            yield store

    def create(self, doc_id, statement, constraints, attachments, *, prior_thread_id=None, solution_guidance=""):
        with self._store(doc_id) as store, store.atomic():
            create_task(store.db, statement, constraints, attachments, prior_thread_id, solution_guidance=solution_guidance)

    def _read(self, db, doc_id):
        state = read_task(db)
        if state["status"] in ("pending", "running") and doc_id not in self.workers:
            state.update(status="failed", error="拆题尚未完成，可从原材料重试。")
        return state

    def _material_path(self, db, doc_id, file):
        path = Path(self.material_cache.name) / doc_id / file
        if not path.exists():
            data, = db.execute("SELECT data FROM project_attachments WHERE file=?", (file,)).fetchone()
            path.parent.mkdir(exist_ok=True)
            staging = path.with_suffix(".tmp")
            staging.write_bytes(data)
            staging.replace(path)
        return path

    def get(self, doc_id, *, for_solver=False):
        with self.lock, self._store(doc_id) as store:
            state = self._read(store.db, doc_id)
            attachments = state.pop("attachments", [])
            if state["status"] != "none":
                state["original_constraints"] = state["task_constraints"]
                state["task_constraints"] = effective_constraints(state)
            if for_solver:
                state["input_model_summaries"] = {a["name"]: a["summary"] for a in attachments if "summary" in a}
                state["solver_image_paths"] = [str(self._material_path(store.db, doc_id, a["file"]))
                                               for a in attachments if "mime" in a]
        state["attachment_names"] = [a["name"] for a in attachments]
        state["model_sources"] = {a["name"]: "attachment:" + a["name"] for a in attachments if "summary" in a}
        checkpoint = state.pop("planning_checkpoint", None)
        requests = state.pop("planning_requests", [])
        if not for_solver:
            state.pop("prior_thread_id", None)
            if checkpoint or requests:
                completed = checkpoint.get("completed", {}) if isinstance(checkpoint, dict) else {}
                partial = {}
                if isinstance(completed, dict):
                    for segment in completed.values():
                        if isinstance(segment, dict):
                            partial.update({key: items for key, items in segment.items() if key in BRIEF_FIELDS
                                            and isinstance(items, list) and all(isinstance(i, str) for i in items)})
                state["planning_progress"] = {"completed_segments": list(completed) if isinstance(completed, dict) else [],
                                              "partial_brief": partial, "requests": requests}
        return state

    def model_path(self, doc_id, name):
        with self.lock, self._store(doc_id) as store:
            for a in read_task(store.db).get("attachments", []):
                if a["name"] == name and "summary" in a:
                    return self._material_path(store.db, doc_id, a["file"])
        raise ValueError("当前工程没有这个模型附件")

    def start(self, doc_id, *, revision=None, prior_thread_id=None):
        with self.lock, self._store(doc_id) as store:
            state = self._read(store.db, doc_id)
            if state["status"] == "none":
                raise ValueError("当前工程没有拆题材料")
            if self.closing.is_set():
                raise ValueError("服务正在关闭")
            if revision is not None:
                expected = revision["expected_version"]
                if type(expected) is not int or expected < 1:
                    raise ValueError("拆题版本号无效")
                if expected != state["brief_version"]:
                    raise BriefConflict("拆题清单版本已改变，请刷新后重试")
            if revision is None or "clarification" not in revision:
                if state["status"] == "ready" or doc_id in self.workers:
                    return
            else:
                clarification = revision["clarification"]
                if not isinstance(clarification, str) or len(clarification) > 20000:
                    raise ValueError("请提交至多 20000 字的澄清")
                if doc_id in self.workers:
                    raise BriefConflict("拆题正在进行，完成后可重新理解")
                previous = {key: state.get(key) for key in ("brief_version", "created_at", "status", "brief", "error")}
                if scene := state.get("planning_scene"):
                    previous["planning_scene"] = {key: scene[key] for key in
                                                  ("models", "branch", "step", "world_version") if key in scene}
                state["brief_history"].append(previous)
                state.update(brief_version=expected + 1, created_at=time(), brief=None,
                             prior_thread_id=prior_thread_id)
                if clarification.strip():
                    state["clarifications"].append({"version": expected + 1, "text": clarification.strip()})
                for key in ("planning_checkpoint", "planning_requests", "planning_scene"):
                    state.pop(key, None)
            state.update(status="running", error=None)
            save_task(store.db, state)
            thread = Thread(target=self._run, args=(doc_id, state), daemon=True)
            self.workers[doc_id] = thread
            try:
                thread.start()
            except RuntimeError:
                self.workers.pop(doc_id, None)
                raise

    def _run(self, doc_id, state):
        def persist():
            with self._store(doc_id) as store:
                save_task(store.db, state)

        def save_checkpoint(checkpoint):
            state["planning_checkpoint"] = checkpoint
            persist()

        def record_request(event):
            requests = state.setdefault("planning_requests", [])
            if requests and requests[-1]["started_at"] == event["started_at"]:
                requests[-1] = event
            else:
                requests.append(event)
            persist()

        try:
            inputs = []
            models = []
            with self._store(doc_id) as store:
                settings = read_project_settings(store.db)
                for a in state["attachments"]:
                    if "summary" in a:
                        inputs.append({"name": a["name"], "summary": a["summary"]})
                        models.append((a["name"], self._material_path(store.db, doc_id, a["file"])))
                    else:
                        row = store.db.execute("SELECT data FROM project_attachments WHERE file=?", (a["file"],)).fetchone()
                        encoded = base64.b64encode(row[0]).decode("ascii")
                        inputs.append({"name": a["name"], "image_url": f"data:{a['mime']};base64,{encoded}"})
            try:
                state["planning_scene"] = prepare_planning_scene(self.documents, doc_id, models, settings)
            except (ValueError, OSError) as exc:
                raise ValueError(f"准备工程模型失败：{exc}") from exc
            persist()
            brief = run_task_planner(state["task_statement"], effective_constraints(state), load_config(self.config_path),
                                     attachments=inputs, planning_scene=state["planning_scene"], cancelled=self.closing.is_set,
                                     solution_guidance=state.get("solution_guidance", ""),
                                     checkpoint=state.get("planning_checkpoint"), save_checkpoint=save_checkpoint,
                                     on_diagnostic=record_request)
            state.update(status="ready", brief=brief)
        except (ValueError, OSError) as exc:
            state.update(status="failed", error=str(exc))
        except Exception:
            state.update(status="failed", error="拆题服务未能完成本次请求，可重试。")
        finally:
            with self.lock:
                try:
                    with self._store(doc_id) as store:
                        save_task(store.db, state)
                finally:
                    self.workers.pop(doc_id, None)

    def close(self):
        self.closing.set()
        with self.lock:
            threads = list(self.workers.values())
        for thread in threads:
            thread.join()
        self.material_cache.cleanup()
