from threading import Event
from unittest.mock import Mock

from tests.test_documents import request, serve
from tests.test_task_brief_projects import wait_for_brief


def test_reunderstand_versions_original_and_effective_material(tmp_path, monkeypatch):
    entered = Event()
    resume = Event()
    planned = []

    def plan(statement, constraints, config, **options):
        assert options["solution_guidance"] == "先查截面"
        assert "先查截面" not in constraints
        planned.append((statement, constraints, options["planning_scene"]))
        if len(planned) == 2:
            entered.set()
            assert resume.wait(5)
            raise ValueError("模拟本段失败")
        return {"tasks": [statement], "constraints": [], "inputs": [], "unknowns": [],
                "deliverables": ["测量值"], "steps": [f"按第 {len(planned)} 次材料测量"]}

    monkeypatch.setattr("angrid.agent.config.PROJECT_ROOT", tmp_path / "repo")
    monkeypatch.setattr("angrid.agent.task_briefs.run_task_planner", plan)
    monkeypatch.setattr("angrid.agent.task_briefs.load_config", lambda _: None)
    path = tmp_path / "projects.sqlite"
    with serve(path) as server:
        code, response = request(server, "POST", "/api/documents", {
            "name": "已澄清的题目", "task_statement": "测量门洞中心", "task_constraints": "精确到毫米",
            "solution_guidance": "先查截面"})
        assert code == 201
        doc = response["document"]["id"]
        root = "/api/documents/" + doc
        url = root + "/task-brief"
        first = wait_for_brief(server, root, "ready")
        assert first["brief_version"] == 1 and first["clarifications"] == []
        server.agent._store(doc).set_thread_id(doc, "version-1-thread")
        note = "沿墙厚取中面"
        revise = {"expected_version": 1, "clarification": note}
        try:
            assert request(server, "POST", url, revise)[0] == 202
            assert entered.wait(3)
            assert request(server, "POST", url, revise)[0] == 409
            assert request(server, "POST", url, {**revise, "expected_version": 2})[0] == 409
            assert request(server, "POST", root + "/agent", {"message": "开始"})[0] == 409
        finally:
            resume.set()
        failed = wait_for_brief(server, root, "failed")
        assert failed["brief_history"][0]["brief"] == first["brief"]
        assert failed["original_constraints"] == "精确到毫米" and note in failed["task_constraints"]
        assert request(server, "POST", url, {"expected_version": 1})[0] == 409
        assert request(server, "POST", url, {"expected_version": 2})[0] == 202
        second = wait_for_brief(server, root, "ready")
        assert second["brief_version"] == 2 and second["created_at"] > first["created_at"]
        assert len(second["brief_history"]) == 1 and planned[1] == planned[2]
        assert request(server, "POST", url, {"clarification": "", "expected_version": 2})[0] == 202
        third = wait_for_brief(server, root, "ready")
        assert third["clarifications"] == [{"version": 2, "text": note}]
        assert planned[3] == planned[2]

    with serve(path) as reopened:
        assert wait_for_brief(reopened, root, "ready") == third
        send = Mock(return_value={"status": "running"})
        monkeypatch.setattr(reopened.agent, "send", send)
        assert request(reopened, "POST", root + "/agent", {"message": "解题", "expected_version": 2})[0] == 409
        send.assert_not_called()
        assert request(reopened, "POST", root + "/agent", {"message": "解题", "expected_version": 3})[0] == 202
        packet = send.call_args.kwargs["task_brief"]
        assert packet["prior_thread_id"] == "version-1-thread"
        assert (packet["task_statement"], packet["task_constraints"]) == planned[3][:2]
        assert packet["brief"] == third["brief"]
        agent_state = reopened.agent.get_state(doc)
        monkeypatch.setattr(reopened.agent, "get_state", lambda _: {**agent_state, "status": "running"})
        assert request(reopened, "POST", url, {"clarification": "切换口径", "expected_version": 3})[0] == 409
        assert reopened.briefs.get(doc) == third
        archive = request(reopened, "GET", root + "/file")[1]
    with serve(tmp_path / "portable.sqlite") as portable:
        code, response = request(portable, "POST", "/api/documents/import", archive)
        assert code == 201
        copied = portable.briefs.get(response["document"]["id"])
        assert copied["brief_history"] == third["brief_history"]
        assert copied["task_constraints"] == third["task_constraints"]
