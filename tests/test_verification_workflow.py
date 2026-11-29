from hashlib import sha256
import json
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest

from angrid.agent import delivery_review
from angrid.agent.structured_response import TransientModelError
from angrid.agent.verified_exports import export_verified_glbs, verified_export_path
from tests.test_documents import request, serve


@pytest.mark.parametrize("decisions,expected", [
    (["passed"], "passed"),
    (["needs_revision", "passed"], "passed"),
    (["needs_revision", "needs_revision"], "stopped"),
])
def test_only_one_solver_repair(tmp_path, monkeypatch, decisions, expected):
    with serve(tmp_path / "project.sqlite3") as server:
        agent = server.agent
        solver = Mock(return_value=("completed", "已完成", None))
        monkeypatch.setattr(agent, "_run_turn", solver)
        review = Mock(side_effect=[{
            "status": status, "summary": "逐项检查", "feedback": "复核边长", "artifacts": [],
            "checks": [{"requirement": "边长", "status": status, "evidence": [], "reason": "检查测量回执"}],
        } for status in decisions])
        monkeypatch.setattr(delivery_review, "review_delivery", review)
        job = {"run_id": uuid4().hex, "rounds": [], "status": "solving"}
        config = SimpleNamespace(model="model", reasoning_effort="high", api_key="test")
        agent._solve_and_verify("default", "测量方块", job, config, "codex", {"status": "ready"})
        saved = agent._store("default").session("default")["verification"]
        assert saved["status"] == expected
        assert [r["status"] for r in saved["rounds"]] == decisions
        assert solver.call_count == review.call_count == len(decisions)
        if len(decisions) == 2:
            assert "复核边长" in solver.call_args.args[1]
            assert saved["rounds"][0]["trace_id"] != saved["rounds"][1]["trace_id"]


@pytest.mark.parametrize("solver_status,expected", [("completed", "skipped"), ("failed", "failed")])
def test_explicit_skip_preserves_solver_outcome_without_starting_review(tmp_path, monkeypatch, solver_status, expected):
    with serve(tmp_path / "project.sqlite3") as server:
        agent = server.agent
        solver = Mock(return_value=(solver_status, "答复", None))
        review = Mock()
        monkeypatch.setattr(agent, "_run_turn", solver)
        monkeypatch.setattr(delivery_review, "review_delivery", review)
        config = SimpleNamespace(model="model", reasoning_effort="high", api_key="test")
        job = {"run_id": uuid4().hex, "status": "solving", "rounds": [], "skip_review": True}
        agent._solve_and_verify("default", "测量方块", job, config, "codex", {"status": "ready"})
        saved = agent._store("default").session("default")["verification"]
        assert saved["status"] == expected and saved["rounds"] == []
        solver.assert_called_once()
        review.assert_not_called()


def test_cancel_during_review_skips_repair_and_publication(tmp_path, monkeypatch):
    with serve(tmp_path / "project.sqlite3") as server:
        agent = server.agent
        solver = Mock(return_value=("completed", "已完成", None))
        monkeypatch.setattr(agent, "_run_turn", solver)
        def cancel(*args):
            agent._cancelled.add("default")
            return {"status": "passed", "artifacts": []}
        monkeypatch.setattr(delivery_review, "review_delivery", cancel)
        job = {"run_id": uuid4().hex, "rounds": [], "status": "solving"}
        config = SimpleNamespace(model="model", reasoning_effort="high", api_key="test")
        agent._solve_and_verify("default", "测量", job, config, "codex", {"status": "ready"})
        saved = agent._store("default").session("default")["verification"]
        assert saved["status"] == "cancelled" and saved["rounds"] == []
        solver.assert_called_once()


@pytest.mark.parametrize("outcome, expected, count", [
    ("recover", "passed", 2), ("exhausted", "failed", 2), ("cancel", "cancelled", 1),
    ("invalid", "failed", 1),
])
def test_review_request_reuses_solver_report_and_honors_cancellation(tmp_path, monkeypatch, outcome, expected, count):
    with serve(tmp_path / "project.sqlite3") as server:
        agent = server.agent
        config = SimpleNamespace(model="model", reasoning_effort="high", api_key="test")
        solver = Mock(return_value=("completed", "唯一求解报告", None))
        monkeypatch.setattr(agent, "_run_turn", solver)
        criteria = [{"requirement_id": "R1", "requirement": "核对当前工程", "source": "核对当前工程",
                     "evidence_kind": "state"}]
        checklist = Mock(return_value=criteria)
        monkeypatch.setattr("angrid.agent.verifier.build_review_requirements", checklist)
        payloads = []

        async def provider(config, payload, timeout):
            payloads.append(payload)
            if outcome == "invalid":
                raise ValueError("无效响应")
            if outcome == "cancel":
                agent._cancelled.add("default")
            if len(payloads) == 1 or outcome == "exhausted":
                raise TransientModelError("模型请求超时")
            packet = json.loads(payload["input"][0]["content"][0]["text"])
            evidence = packet["project_evidence"]["records"]
            snapshot = next(ref for ref, record in evidence.items() if record.get("current"))
            return {"status": "passed", "summary": "已复核快照", "feedback": "", "requires_model_export": False,
                    "exports": [], "checks": [{"requirement_id": "R1", "requirement": "核对当前工程",
                    "status": "passed", "reason": "已读取快照", "evidence": [snapshot]}]}

        monkeypatch.setattr("angrid.agent.verifier._request_review", provider)
        job = {"run_id": uuid4().hex, "rounds": [], "status": "solving"}
        agent._solve_and_verify("default", "核对当前工程", job, config, "codex", {"task_statement": "核对当前工程"})
        saved = agent._store("default").session("default")["verification"]
        assert saved["status"] == expected and saved["requirements"] == criteria
        assert len(payloads) == count
        assert all(payload is payloads[0] for payload in payloads)
        assert json.loads(payloads[0]["input"][0]["content"][0]["text"])["solver_claim"] == "唯一求解报告"
        requests = saved["requests"]
        assert [entry["attempt"] for entry in requests] == list(range(1, count + 1))
        assert {entry["context"]["stage"] for entry in requests} == {"review"}
        assert len({entry["context"]["request_id"] for entry in requests}) == 1
        assert requests[-1]["event"] == {"recover": "completed", "cancel": "cancelled"}.get(outcome, "failed")
        solver.assert_called_once()
        checklist.assert_called_once()


def test_persisted_checklist_survives_review_failure_and_export_review_records_its_own_stage(tmp_path, monkeypatch):
    # Exercise the original HTTP agent-state endpoint while the model request is still running.
    with serve(tmp_path / "project.sqlite3") as server:
        from angrid.agent import verifier
        config = SimpleNamespace(model="model", reasoning_effort="low", api_key="private-test-key",
                                 base_url="https://provider.test")
        original_client = httpx.AsyncClient
        job = {"run_id": uuid4().hex, "rounds": [], "status": "verifying"}
        store = server.agent._store("default")
        def publish(status):
            job["status"] = status
            store.save_verification("default", job)

        def saved():
            code, state = request(server, "GET", "/api/documents/default/agent")
            assert code == 200
            return state["verification"]

        failed_attempts = 0
        def service(http_request):
            nonlocal failed_attempts
            payload = json.loads(http_request.content)
            stage = saved()["requests"][-1]
            assert stage["event"] == "sending" and stage["sending_ms"] is not None
            if stage["context"]["stage"] == "requirements":
                result = {"requirements": [{"source_id": "T1", "requirement": "交付网格", "evidence_kind": "model_file"}]}
            elif stage["context"]["stage"] == "review":
                if failed_attempts < 2:
                    failed_attempts += 1
                    return httpx.Response(503)
                material = json.loads(payload["input"][0]["content"][0]["text"])
                target = material["project_evidence"]["snapshots"][0]
                result = {"status": "request_exports", "summary": "读取交付文件", "checks": [], "feedback": "",
                          "requires_model_export": True, "exports": [{"document_id": target["document_id"],
                          "branch": target["branch"], "step": target["step"], "filename": "cube.glb",
                          "entity_ids": [], "part_ids": [], "surface": "exact"}]}
            else:
                assert stage["context"]["stage"] == "export_review"
                material = json.loads(payload["input"][0]["content"][0]["text"])
                assert "export:cube.glb" in material["project_evidence"]["records"]
                result = {"status": "passed", "summary": "已核对回读", "feedback": "", "requires_model_export": True,
                          "checks": [{"requirement_id": "R1", "requirement": "交付网格", "status": "passed",
                                      "reason": "已回读", "evidence": ["export:cube.glb"]}]}
            return httpx.Response(200, json={"status": "completed", "output": [{"type": "message", "content": [
                {"type": "output_text", "text": json.dumps(result, ensure_ascii=False)}]}]})

        monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original_client(transport=httpx.MockTransport(service), **kw))
        args = (server.documents, server.calls, "default", [job["run_id"]], {"task_statement": "交付网格"}, "private-solver-report",
                "交付网格", config, publish, lambda: False)
        with pytest.raises(TransientModelError):
            delivery_review.review_delivery(*args, job)
        job = saved()
        assert job["requirements"][0]["source"] == "交付网格"
        assert [r["event"] for r in job["requests"]] == ["completed", "failed", "failed"]
        # A fresh invocation starts from the persisted job and bypasses checklist generation.
        with monkeypatch.context() as patch:
            patch.setattr(verifier, "build_review_requirements", Mock(side_effect=AssertionError("regenerated checklist")))
            verdict = delivery_review.review_delivery(*args, job)
        assert verdict["status"] == "passed", verdict["summary"]
        attempts = saved()["requests"]
        assert [r["context"]["stage"] for r in attempts] == ["requirements", "review", "review", "review", "export_review"]
        assert [r["attempt"] for r in attempts] == [1, 1, 2, 1, 1]
        assert attempts[-1]["event"] == "completed" and attempts[-1]["output_chars"] > 0
        assert attempts[-1]["first_output_ms"] is not None and attempts[-1]["http_status"] == 200
        assert config.api_key not in json.dumps(attempts) and "private-solver-report" not in json.dumps(attempts)


def test_download_requires_accepted_round_and_intact_file(tmp_path):
    db = tmp_path / "project.sqlite3"
    with serve(db) as server:
        run = uuid4().hex
        artifact, = export_verified_glbs(server.documents, "default", run, [
            {"filename": "方块.glb", "surface": "exact", "branch": "main", "step": 1},
        ])
        url = artifact["download_url"]
        store = server.agent._store("default")
        saved = {"run_id": uuid4().hex, "status": "verifying", "rounds": [
            {"status": "passed", "export_run_id": run, "artifacts": [artifact]}]}
        store.save_verification("default", saved)
        assert request(server, "GET", url)[0] == 404
        saved["status"] = "passed"
        store.save_verification("default", saved)
        code, data = request(server, "GET", url)
        assert code == 200 and data[:4] == b"glTF" and sha256(data).hexdigest() == artifact["sha256"]
        other = request(server, "POST", "/api/documents", {"name": "other"})[1]["document"]["id"]
        assert request(server, "GET", url.replace("/default/", "/" + other + "/"))[0] == 404
        pending = {"run_id": uuid4().hex, "status": "exporting", "rounds": []}
        store.save_verification("default", pending)
        assert store.session("default")["verification"] == pending
    with serve(db) as reopened:
        store = reopened.agent._store("default")
        assert store.session("default")["verification"]["status"] == "interrupted"
        assert request(reopened, "GET", url) == (200, data)
        path = verified_export_path(reopened.documents, "default", run, artifact["filename"])
        path.write_bytes(b"modified")
        assert request(reopened, "GET", url)[0] == 409
