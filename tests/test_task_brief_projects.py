import base64
from contextlib import closing
from io import BytesIO
import json
from pathlib import Path
import sqlite3
from threading import Event
from time import monotonic, sleep
from unittest.mock import Mock

from PIL import Image
import pytest
import trimesh

from angrid.agent.config import AgentConfig
from angrid.agent.runtime import AgentRuntime
from angrid.agent.store import DEFAULT_PROJECT_SETTINGS
from angrid.agent.task_inputs import prepare_task_inputs
from tests.test_documents import call, request, serve


def wait_for_brief(server, url, status):
    deadline = monotonic() + 5
    while monotonic() < deadline:
        code, state = request(server, "GET", url + "/task-brief")
        assert code == 200
        if state["status"] == status:
            return state
        sleep(.02)
    raise AssertionError(state)


@pytest.mark.parametrize("entry", ["task-brief", "agent"])
def test_unplanned_project_starts_planner_before_first_solver_turn(tmp_path, monkeypatch, entry):
    release = Event()
    statement = "检查房间的通道宽度"
    generated = {"tasks": [statement], "constraints": [], "inputs": [], "unknowns": [],
                 "deliverables": ["报告宽度"], "steps": ["确定通道边界"]}

    def plan(task, limits, config, *, attachments, cancelled, **progress):
        assert task == statement and not attachments
        assert progress.get("solution_guidance") == ("可先取截面" if entry == "task-brief" else "")
        assert release.wait(timeout=4)
        return generated

    monkeypatch.setattr("angrid.agent.config.PROJECT_ROOT", tmp_path / "repo")
    monkeypatch.setattr("angrid.agent.task_briefs.run_task_planner", plan)
    monkeypatch.setattr("angrid.agent.task_briefs.load_config",
                        lambda _: AgentConfig("https://example.test", "model", "high", "test-key"))
    with serve(tmp_path / "projects.sqlite") as server:
        doc_id = request(server, "POST", "/api/documents", {"name": "旧工程"})[1]["document"]["id"]
        url = "/api/documents/" + doc_id
        server.agent.get_state(doc_id)
        server.agent._store(doc_id).set_thread_id(doc_id, "unplanned-session")
        send = Mock(return_value={"status": "running"})
        monkeypatch.setattr(server.agent, "send", send)
        fields = {"task_statement": statement, "task_constraints": "毫米",
                  "solution_guidance": "可先取截面"} if entry == "task-brief" else {"message": statement}
        try:
            assert request(server, "POST", url + "/agent", {"message": " "})[0] == 400
            code, result = request(server, "POST", url + "/" + entry, fields)
            assert code == 202, result
            if entry == "agent":
                assert result["status"] == "idle" and result["turns"] == []
                result = result["task_brief"]
            assert result["status"] == "running" and result["task_statement"] == statement
            assert "prior_thread_id" not in result
            assert request(server, "POST", url + "/task-brief", {"task_statement": "覆盖题面"})[0] == 400
            assert request(server, "POST", url + "/agent", {"message": "直接解题"})[0] == 409
            send.assert_not_called()
        finally:
            release.set()
        ready = wait_for_brief(server, url, "ready")
        assert ready["brief"] == generated and ready["task_statement"] == statement
        assert request(server, "POST", url + "/agent", {"message": "开始"})[0] == 202
        packet = send.call_args.kwargs["task_brief"]
        assert packet["prior_thread_id"] == "unplanned-session"
        assert packet["task_constraints"] == fields.get("task_constraints", "")
        assert packet.get("solution_guidance", "") == fields.get("solution_guidance", "")
        send.assert_called_once_with(doc_id, "开始", task_brief=packet)


def test_planner_waits_for_all_model_imports_on_retry(tmp_path, monkeypatch):
    from angrid.agent import planning_scene

    files = []
    for name, side in (("first.glb", .2), ("second.glb", .3)):
        data = trimesh.creation.box(extents=(side, side, side)).export(file_type="glb")
        files.append({"name": name, "data_url": "data:model/gltf-binary;base64," + base64.b64encode(data).decode()})

    write = planning_scene._write

    def fail_second_import(session, tool, args, message, call_id=None):
        if tool == "import_model" and args["source_path"] == "attachment:second.glb":
            raise ValueError("second.glb import interrupted")
        return write(session, tool, args, message, call_id)

    plan = Mock(return_value={"tasks": ["量边长"], "constraints": [], "inputs": [], "unknowns": [],
                              "deliverables": ["尺寸"], "steps": ["分别测量两个模型"]})
    monkeypatch.setattr("angrid.agent.task_briefs.run_task_planner", plan)
    monkeypatch.setattr("angrid.agent.task_briefs.load_config", lambda _: None)
    with serve(tmp_path / "projects.sqlite") as server:
        with monkeypatch.context() as failure:
            failure.setattr(planning_scene, "_write", fail_second_import)
            code, reply = request(server, "POST", "/api/documents", {
                "name": "双模型", "task_statement": "测量两个模型", "task_attachments": files})
            assert code == 201, reply
            doc_id = reply["document"]["id"]
            url = "/api/documents/" + doc_id
            assert "second.glb" in wait_for_brief(server, url, "failed")["error"]
            placed = call(server, doc_id, "state_read")["result"]["world"]["entities"]
            assert [e["id"] for e in placed] == ["first"]
            plan.assert_not_called()

        assert request(server, "POST", url + "/task-brief", {})[0] == 202
        ready = wait_for_brief(server, url, "ready")
        plan.assert_called_once()
        scene = plan.call_args.kwargs["planning_scene"]
        assert scene == ready["planning_scene"]
        assert [m["entity_ids"] for m in scene["models"]] == [["first"], ["second"]]
        assert scene["step"] == scene["entity_count"] == 2


def test_task_materials_survive_retry_restart_and_project_branch(tmp_path, monkeypatch):
    statement = "量取上传件在上下方向的高度。"
    constraints = "只读；精确到 1 mm。"
    original = trimesh.creation.box(extents=(.4, .3, .2)).export(file_type="glb")
    image = BytesIO()
    Image.new("RGB", (4, 6), "#104060").save(image, format="PNG")
    files = [
        {"name": "未命名零件.glb", "data_url": "data:model/gltf-binary;base64," + base64.b64encode(original).decode()},
        {"name": "侧视图.png", "data_url": "data:image/png;base64," + base64.b64encode(image.getvalue()).decode()},
    ]
    entered = Event()
    release = Event()
    requests = []
    generated = {"tasks": ["确定高度"], "constraints": [constraints], "inputs": ["未命名零件.glb"],
                 "unknowns": ["实测高度"], "deliverables": ["高度值"], "steps": ["核对附件与高度方向"]}

    def planner(task, limits, config, *, attachments, planning_scene, cancelled, checkpoint, save_checkpoint,
                on_diagnostic, solution_guidance):
        assert solution_guidance == "可先取截面"
        requests.append((task, limits, attachments))
        assert len(planning_scene["entities"]) == 1
        if len(requests) == 1:
            assert checkpoint is None
            save_checkpoint({"completed": {"scope": {"tasks": [statement], "deliverables": ["高度值"]}}})
            on_diagnostic({"started_at": 1, "context": {"segment": "materials"}, "event": "timeout"})
            entered.set()
            assert release.wait(timeout=4)
            raise ValueError("测试服务暂时不可用")
        assert checkpoint["completed"]["scope"]["tasks"] == [statement]
        return generated

    monkeypatch.setattr("angrid.agent.config.PROJECT_ROOT", tmp_path / "repo")
    monkeypatch.setattr("angrid.agent.task_briefs.run_task_planner", planner)
    monkeypatch.setattr("angrid.agent.task_briefs.load_config",
                        lambda _: AgentConfig("https://example.test", "model", "high", "test-key"))
    database = tmp_path / "projects.sqlite"
    with serve(database) as server:
        send = Mock(return_value={"status": "running"})
        monkeypatch.setattr(server.agent, "send", send)
        code, created = request(server, "POST", "/api/documents", {"name": "无标签零件", "task_statement": statement,
                                "task_constraints": constraints, "task_attachments": files, "solution_guidance": "可先取截面"})
        assert code == 201, created
        doc_id = created["document"]["id"]
        url = "/api/documents/" + doc_id
        try:
            assert entered.wait(timeout=2)
            wait_for_brief(server, url, "running")
            snapshot = call(server, doc_id, "state_read")
            assert snapshot["state"]["head"] > 0 and len(snapshot["result"]["world"]["entities"]) == 1
            assert request(server, "POST", url + "/agent", {"message": "开始"})[0] == 409
            send.assert_not_called()
        finally:
            release.set()
        failure = wait_for_brief(server, url, "failed")
        assert "暂时不可用" in failure["error"]
        assert request(server, "POST", url + "/agent", {"message": "开始"})[0] == 409

    with serve(database) as reopened:
        assert wait_for_brief(reopened, url, "failed") == failure
        assert request(reopened, "POST", url + "/task-brief", {})[0] == 202
        ready = wait_for_brief(reopened, url, "ready")
        progress = ready["planning_progress"]
        assert progress["completed_segments"] == ["scope"]
        assert progress["partial_brief"]["tasks"] == [statement]
        assert progress["requests"][-1]["event"] == "timeout"
        assert requests[0] == requests[1]
        assert requests[1][:2] == (statement, constraints)
        mesh, image_material = requests[1][2]
        assert mesh["summary"]["triangle_instances"] == 12
        assert image_material["image_url"] == files[1]["data_url"]
        assert ready["brief"] == generated
        assert ready["attachment_names"] == ["未命名零件.glb", "侧视图.png"]
        assert "solver_image_paths" not in ready
        send = Mock(return_value={"status": "running"})
        monkeypatch.setattr(reopened.agent, "send", send)
        assert request(reopened, "POST", url + "/agent", {"message": "开始"})[0] == 202
        solver_packet = send.call_args.kwargs["task_brief"]
        send.assert_called_once_with(doc_id, "开始", task_brief=solver_packet)
        assert Path(solver_packet["solver_image_paths"][0]).read_bytes() == image.getvalue()
        source = solver_packet["model_sources"]["未命名零件.glb"]
        prompt = AgentRuntime._prompt("开始", doc_id, DEFAULT_PROJECT_SETTINGS, task_brief=solver_packet)
        assert all(field in prompt for field in (source, statement, constraints, "核对附件与高度方向", "可先取截面"))
        prepared = call(reopened, doc_id, "state_read")
        assert prepared["state"]["revision"] == snapshot["state"]["revision"]
        imported = call(reopened, doc_id, "import_model", {"source_path": source, "voxel_size_m": .1},
                        call_id="attachment-import", expected_revision=prepared["state"]["revision"])
        assert imported["status"] == "ok", imported
        assert imported["result"]["import_report"]["part_count"] == 1
        state = imported["state"]
        copy = call(reopened, doc_id, "branch_project", {"name": "另一摆位", "source_branch": "main", "step": state["head"]},
                    call_id="brief-copy", session_id=state["session_id"], expected_revision=state["revision"])
        copy_id = copy["result"]["document"]["id"]
        assert wait_for_brief(reopened, "/api/documents/" + copy_id, "ready") == ready
        other = request(reopened, "POST", "/api/documents", {"name": "独立工程"})[1]["document"]["id"]
        code, denied = request(reopened, "POST", "/api/documents/" + other + "/tools/call", {
            "tool": "import_model", "args": {"source_path": source, "voxel_size_m": .1},
            "call_id": "unbound-model", "expected_revision": 0})
        assert code == 400 and denied["status"] == "failed"
        assert request(reopened, "GET", "/api/documents/" + other + "/task-brief")[1]["status"] == "none"

    with serve(database) as reopened:
        assert wait_for_brief(reopened, url, "ready") == ready
        assert wait_for_brief(reopened, "/api/documents/" + copy_id, "ready") == ready
        inherited = call(reopened, copy_id, "history_read")["state"]
        result = call(reopened, copy_id, "import_model", {"source_path": source, "voxel_size_m": .1},
                      call_id="copy-import", expected_revision=inherited["revision"])
        assert result["status"] == "ok" and result["result"]["asset_ref"] == imported["result"]["asset_ref"]
        archive = request(reopened, "GET", url + "/file")[1]

    with serve(tmp_path / "portable.sqlite") as portable:
        code, document = request(portable, "POST", "/api/documents/import", archive)
        assert code == 201, document
        port_id = document["document"]["id"]
        assert portable.briefs.model_path(port_id, "未命名零件.glb").read_bytes() == original
        cursor = call(portable, port_id, "history_read")["state"]
        result = call(portable, port_id, "import_model", {"source_path": source, "voxel_size_m": .1},
                      call_id="portable-import", expected_revision=cursor["revision"])
        assert result["status"] == "ok" and result["result"]["asset_ref"] == imported["result"]["asset_ref"]


@pytest.mark.parametrize("stage", ["pending", "running", "failed", "ready"])
def test_materials_and_precision_travel_with_each_copy(tmp_path, monkeypatch, stage):
    image = BytesIO()
    Image.new("RGB", (3, 4)).save(image, format="PNG")
    file = {"name": "视图.png", "data_url": "data:image/png;base64," + base64.b64encode(image.getvalue()).decode()}
    packet = prepare_task_inputs({"task_statement": "量长度", "task_constraints": "毫米", "task_attachments": [file]})
    generated = {"tasks": ["量长度"], "constraints": [], "inputs": [], "unknowns": [],
                 "deliverables": ["长度"], "steps": ["测量"]}
    settings = {"import_voxel_size_m": .04, "minimum_cell_size_m": .002}
    monkeypatch.setattr("angrid.agent.config.PROJECT_ROOT", tmp_path / "repo")
    monkeypatch.setattr("angrid.agent.task_briefs.load_config", lambda _: None)
    release = Event()
    started = Event()

    def planner(task, limits, config, *, attachments, cancelled, **progress):
        if not started.is_set():
            started.set()
            if stage == "running":
                assert release.wait(timeout=15)
            if stage == "failed":
                raise ValueError("retry me")
        assert attachments[0]["image_url"] == file["data_url"]
        return generated

    monkeypatch.setattr("angrid.agent.task_briefs.run_task_planner", planner)
    with serve(tmp_path / "source.db") as source:
        doc_id = source.documents.create("测量", task=packet)["id"]
        root = "/api/documents/" + doc_id
        assert request(source, "POST", root + "/agent/settings", {"project_settings": settings})[0] == 200
        try:
            if stage != "pending":
                assert request(source, "POST", root + "/task-brief", {})[0] == 202
                assert started.wait(timeout=2)
                wait_for_brief(source, root, stage)
            fork = call(source, doc_id, "branch_project", {"name": "派生"}, expected_revision=0, call_id="copy")
            child = fork["result"]["document"]["id"]
            status, archive = request(source, "GET", root + "/file")
            assert status == 200
        finally:
            release.set()
        with serve(tmp_path / "new-workspace.db") as destination:
            status, reply = request(destination, "POST", "/api/documents/import", archive)
            assert status == 201, reply
            imported = reply["document"]["id"]
            for server, copy_id in ((source, child), (destination, imported)):
                url = "/api/documents/" + copy_id
                brief = server.briefs.get(copy_id, for_solver=True)
                assert (brief["task_statement"], brief["task_constraints"]) == packet[:2]
                assert Path(brief["solver_image_paths"][0]).read_bytes() == image.getvalue()
                assert server.agent.project_settings(copy_id) == settings
                if stage != "ready":
                    assert brief["status"] == "failed"
                    assert request(server, "POST", url + "/task-brief", {})[0] == 202
                assert wait_for_brief(server, url, "ready")["brief"] == generated


def test_upgrade_legacy_task_sidecars_once(tmp_path):
    db_path = tmp_path / "legacy.db"
    with serve(db_path) as server:
        directory = server.documents.directory
        document = server.documents.create("旧工程")
        path = server.documents.get(document["id"]).path
    with closing(sqlite3.connect(path)) as db:
        for table in ("project_geometry_settings", "project_task", "project_attachments"):
            db.execute(f"DROP TABLE {table}")
        db.commit()
    doc_id = document["id"]
    materials = directory / "task-briefs" / doc_id
    materials.mkdir(parents=True)
    state = {"status": "running", "task_statement": "量长度", "task_constraints": "毫米",
             "prior_thread_id": "old", "brief": None, "error": None, "attachments": []}
    legacy = materials / "state.json"
    legacy.write_text(json.dumps(state), encoding="utf-8")
    from angrid.agent.store import AgentStore
    old = AgentStore(directory / "agent-workspaces" / doc_id / "agent.sqlite3")
    settings = old.update_project_settings(doc_id, {"import_voxel_size_m": .05, "minimum_cell_size_m": .005})
    with serve(db_path) as server:
        assert server.agent.project_settings(doc_id) == settings
        migrated = server.briefs.get(doc_id)
        assert migrated["status"] == "failed" and migrated["task_statement"] == "量长度"
    legacy.write_text("{}", encoding="utf-8")
    with serve(db_path) as server:
        assert server.briefs.get(doc_id) == migrated


def test_import_rejects_damaged_task_before_publishing(tmp_path):
    image = BytesIO()
    Image.new("RGB", (3, 4)).save(image, format="PNG")
    data_url = "data:image/png;base64," + base64.b64encode(image.getvalue()).decode()
    packet = prepare_task_inputs({"task_statement": "核对图片", "task_attachments": [
        {"name": "view.png", "data_url": data_url}]})
    with serve(tmp_path / "workspace.db") as server:
        doc = server.documents.create("原工程", task=packet)["id"]
        raw = request(server, "GET", f"/api/documents/{doc}/file")[1]
        count = len(server.documents.catalog()["documents"])
        file = tmp_path / "damaged.angrid"
        for damaged in ("attachment", "brief"):
            file.write_bytes(raw)
            with closing(sqlite3.connect(file)) as db, db:
                if damaged == "attachment":
                    db.execute("UPDATE project_attachments SET data=?", (b"truncated",))
                else:
                    state = json.loads(db.execute("SELECT body FROM project_task").fetchone()[0])
                    state.update(status="ready", brief={})
                    db.execute("UPDATE project_task SET body=?", (json.dumps(state),))
            assert request(server, "POST", "/api/documents/import", file.read_bytes())[0] == 400
            assert len(server.documents.catalog()["documents"]) == count
