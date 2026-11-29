from threading import Event
from time import monotonic, sleep
from unittest.mock import Mock
from uuid import uuid4

import pytest

from angrid.agent.config import AgentConfig
from angrid.persistence.project_data import save_task
from tests.test_documents import serve


BRIEF = {"status": "ready", "task_statement": "原题", "brief_version": 1}


def save_brief(server, version=1):
    with server.documents.use("default") as session, session.locked_store() as store:
        save_task(store.db, {**BRIEF, "brief_version": version})
        store.db.commit()


def old_report(store, trace, text):
    store.start_turn("default", trace, model="test", reasoning_effort="low")
    store.add_event("default", "assistant", "message", text, trace)
    store.finish_turn("default", trace, status="completed", duration_ms=10, exit_code=0)


def verdict(status):
    return {"status": status, "checks": [{"requirement": "尺寸", "status": status, "reason": "查证", "evidence": ["call:1"]}],
            "feedback": "补量高度", "summary": "独立检查", "artifacts": []}


def wait_for_job(agent):
    end = monotonic() + 5
    while monotonic() < end:
        state = agent.get_state("default")
        if state["status"] != "running":
            return state["verification"]
        sleep(.01)
    pytest.fail("verification worker did not finish")


@pytest.fixture(autouse=True)
def local_config(monkeypatch):
    monkeypatch.setattr("angrid.agent.runtime.load_config",
                        lambda path: AgentConfig("https://unit.test", "model", "low", "test-key"))
    monkeypatch.setattr("angrid.agent.runtime.write_codex_config", lambda *args: None)


@pytest.mark.parametrize("after_repair", [False, True])
def test_restart_restores_exact_reports_and_traces_and_deduplicates_requests(tmp_path, monkeypatch, after_repair):
    db = tmp_path / "project.db"
    run, repair, retry = (uuid4().hex for _ in range(3))
    with serve(db) as server:
        save_brief(server)
        store = server.agent._store("default")
        store.add_event("default", "user", "message", "最初请求", run)
        old_report(store, run, "首份答复")
        rounds = []
        if after_repair:
            rounds.append({**verdict("needs_revision"), "attempt": 1, "trace_id": run})
            old_report(store, repair, "返工答复")
        # A legacy run with no brief_version and messages outside the API's displayed event window.
        with store._connect() as connection:
            connection.executemany("INSERT INTO agent_events(document_id,role,event_type,content,created_at) "
                                   "VALUES('default','assistant','progress','other event',0)", [()] * 1001)
        store.set_status("default", "running")
        store.save_verification("default", {"run_id": run, "active_trace_id": repair if after_repair else run,
                                            "status": "verifying", "rounds": rounds, "requirements": ["saved"]})
    with serve(db) as reopened:
        agent = reopened.agent
        state = agent.get_state("default")
        assert state["verification"]["status"] == "interrupted" and state["verification"]["can_retry"]
        assert not any(e["event_type"] == "message" for e in state["events"])
        entered, finish = Event(), Event()
        def review(_docs, _calls, _doc, traces, _brief, answer, original, _config, _publish, _cancelled, job):
            assert traces == ([run, repair] if after_repair else [run])
            assert original == "最初请求" and "首份答复" in answer
            assert ("返工答复" in answer) == after_repair and job["requirements"] == ["saved"]
            entered.set()
            assert finish.wait(5)
            return verdict("needs_revision" if after_repair else "passed")
        review = Mock(side_effect=review)
        monkeypatch.setattr("angrid.agent.delivery_review.review_delivery", review)
        solver = Mock(side_effect=AssertionError("unexpected solver"))
        monkeypatch.setattr(agent, "_run_turn", solver)
        monkeypatch.setattr(agent, "_find_command", lambda _: None)
        with pytest.raises(ValueError, match="已改变"):
            agent.retry_verification("default", task_brief=BRIEF, expected_run_id="stale-run")
        kwargs = dict(task_brief=BRIEF, expected_run_id=run, retry_id=retry)
        try:
            agent.retry_verification("default", **kwargs)
            assert entered.wait(5)
            assert agent.retry_verification("default", **kwargs)["status"] == "running"
        finally:
            finish.set()
        job = wait_for_job(agent)
        assert job["status"] == ("stopped" if after_repair else "passed")
        assert [r["trace_id"] for r in job["rounds"]] == ([run, repair] if after_repair else [run])
        assert not job["can_retry"] and job["retry_ids"] == [retry]
        assert agent.retry_verification("default", **kwargs)["verification"]["status"] == job["status"]
        review.assert_called_once()
        solver.assert_not_called()


def test_repeated_failure_requires_new_retry_id_and_allows_exactly_one_feedback_repair(tmp_path, monkeypatch):
    with serve(tmp_path / "project.db") as server:
        save_brief(server)
        agent = server.agent
        store = agent._store("default")
        run, retry = uuid4().hex, uuid4().hex
        store.add_event("default", "user", "message", "最初请求", run)
        old_report(store, run, "旧答复")
        store.save_verification("default", {"run_id": run, "status": "failed", "rounds": []})
        review = Mock(side_effect=[ValueError("review failed"), verdict("needs_revision"), verdict("needs_revision")])
        monkeypatch.setattr("angrid.agent.delivery_review.review_delivery", review)
        solver = Mock(return_value=("completed", "补量后答复", None))
        monkeypatch.setattr(agent, "_run_turn", solver)
        monkeypatch.setattr(agent, "_find_command", lambda cmd: "test-codex")
        kwargs = dict(task_brief=BRIEF, expected_run_id=run, retry_id=retry)
        agent.retry_verification("default", **kwargs)
        assert wait_for_job(agent)["can_retry"]
        agent.retry_verification("default", **kwargs)
        assert review.call_count == 1
        kwargs["retry_id"] = uuid4().hex
        agent.retry_verification("default", **kwargs)
        assert wait_for_job(agent)["status"] == "stopped"
        solver.assert_called_once()
        assert "补量高度" in solver.call_args.args[1]
        assert "旧答复" in review.call_args.args[5] and "补量后答复" in review.call_args.args[5]
        assert review.call_count == 3


def test_new_brief_and_incomplete_solver_are_ineligible(tmp_path):
    with serve(tmp_path / "project.db") as server:
        save_brief(server)
        agent = server.agent
        store = agent._store("default")
        run = uuid4().hex
        store.add_event("default", "user", "message", "原请求", run)
        store.save_verification("default", {"run_id": run, "rounds": [], "status": "failed"})
        assert not agent.get_state("default")["verification"]["can_retry"]
        with pytest.raises(ValueError, match="答复"):
            agent.retry_verification("default", task_brief=BRIEF)
        old_report(store, run, "原答复")
        assert agent.get_state("default")["verification"]["can_retry"]
        save_brief(server, 2)
        assert not agent.get_state("default")["verification"]["can_retry"]
        with pytest.raises(ValueError, match="版本"):
            agent.retry_verification("default", task_brief=BRIEF)
