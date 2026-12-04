import asyncio
import io
import json
import sys
from threading import Thread
import tomllib

import pytest

from angrid.agent.config import AgentConfig
from angrid.agent.planner import planned_read_templates
from angrid.agent.runtime import AgentRuntime
from angrid.transport.server import create_server


def test_planned_templates_respect_profile_read_effect_and_explicit_names():
    assert planned_read_templates(["复核线段经过的格子，按次序记录材料。"], "voxel") == []
    steps = ["执行trace-segment复核，必要时再次使用 trace-segment。",
             "读取 state_read，再用 geometry-query-spatial 的 signed-distance 计算距离。",
             "然后执行 model-instantiate-geometry-assets，再检查 unknown-op。"]
    trace, state = planned_read_templates(steps, "voxel")
    assert trace["name"] == "geometry-query-spatial" and trace["include_diagnostics"] is True
    assert trace["arguments"] == {"asset_ref": "<asset_ref>", "part_id": "<part_id>",
                                  "operations": [{"op": "trace-segment", "start": "<start>", "end": "<end>"}]}
    assert state == {"name": "state_read", "arguments": {}}
    assert planned_read_templates(["geometry-query-spatial"], "full") == []
    full_trace, full_state, distance = planned_read_templates(steps, "full")
    assert (full_trace, full_state) == (trace, state)
    assert distance["arguments"]["operations"][0]["op"] == "signed-distance"


def test_planned_methods_use_catalog_operations_and_require_a_chosen_method():
    plate = "用 voxel 模式对部件做一次沿 +X 的线段穿越，记录根域内各段原始四态。"
    trace, material = planned_read_templates([plate, "使用 HDDA 穿过同一部件。", "批量查询最细格材料。"], "voxel")
    assert trace["arguments"]["operations"] == [{"op": "trace-segment", "start": "<start>", "end": "<end>"}]
    assert material["arguments"]["operations"][0]["op"] == "material-vdb"
    assert trace["include_diagnostics"] is material["include_diagnostics"] is True
    assert planned_read_templates(["执行对偶轮廓重建。"], "voxel") == []
    dual, = planned_read_templates(["执行对偶轮廓重建。"], "full")
    assert dual["arguments"]["operations"][0]["op"] == "dual-contour"


@pytest.mark.parametrize("step", [
    "若现有证据不足，使用 HDDA 穿越体素。", "必要时使用 trace-segment。", "不要执行 state_read。",
    "在体素上做线段穿越或改用砖页选格。", "Use HDDA, or query material-vdb.", "执行 HDDA 和砖页选格。",
    "引用上一步的线段穿越回执，列出四态。", "复用 trace-segment 的执行编号。", "使用名为 HDDA 的资产。",
    "检查源面的线段穿越位置，另记体素四态。", "读取线段材料区间的投影截图。",
    "请使用 OpenVDB 加载这个文件。", "执行未注册的查询 HDDA-experimental。"
])
def test_planned_methods_defer_ambiguous_conditional_or_reused_operations(step):
    assert planned_read_templates([step], "voxel") == []


def test_task_brief_reaches_solver_with_current_document_only(tmp_path, monkeypatch):
    import angrid.agent.config as config_module
    import angrid.agent.runtime as runtime_module

    document_id = "b" * 32
    trace = "solver-1"
    monkeypatch.setattr(config_module, "PROJECT_ROOT", tmp_path / "repo")
    monkeypatch.setattr(runtime_module.Path, "home", lambda: tmp_path / "user")
    runtime = AgentRuntime(tmp_path / "state", 8123)
    config = AgentConfig("https://example.test/v1", "model", "high", "secret")
    launched = {}

    class FakeProcess:
        def __init__(self, command, **kwargs):
            launched.update(command=command, cwd=kwargs["cwd"])
            self.stdin = io.StringIO()
            self.stdin.close = lambda: launched.update(prompt=self.stdin.getvalue())
            self.stdout = iter([json.dumps({"type": "turn.completed", "last_agent_message": "ok"})])

        def wait(self):
            return 0

        def poll(self):
            return 0

    monkeypatch.setattr(runtime_module.subprocess, "Popen", FakeProcess)
    task_brief = {"task_statement": "测量附件模型的高度。", "task_constraints": "精确到毫米。",
                  "brief": {"deliverables": ["实测高度"], "steps": ["用 state_read 核对姿态。"]},
                  "attachment_names": ["sample.glb", "mark.png"],
                  "model_sources": {"sample.glb": "attachment:sample.glb"},
                  "solver_image_paths": [str(tmp_path / "attachments" / "mark.png")]}
    try:
        runtime._store(document_id).start_turn(document_id, trace, model=config.model, reasoning_effort="high")
        runtime._run_turn(document_id, "开始", trace, config, sys.executable, task_brief=task_brief)
        assert runtime._store(document_id).session(document_id)["turns"][0]["status"] == "completed"
        assert not launched["cwd"].is_relative_to(config_module.PROJECT_ROOT)
        assert "--dangerously-bypass-approvals-and-sandbox" not in launched["command"]
        assert "--image" in launched["command"] and task_brief["solver_image_paths"][0] in launched["command"]
        prompt = launched["prompt"]
        assert '{"name":"state_read","arguments":{}}' in prompt
        for supplied in ("测量附件模型的高度。", "精确到毫米。", "实测高度", "attachment:sample.glb", "mark.png"):
            assert supplied in prompt
        for hidden in (task_brief["solver_image_paths"][0], "SKILL.md", "workflows.md", "motion-check", "装配配合按两轮"):
            assert hidden not in prompt
        cfg = tomllib.loads((config_module.project_codex_home(document_id) / "config.toml").read_text("utf-8"))
        assert "--task-brief" in cfg["mcp_servers"]["angrid"]["args"]
        assert cfg["mcp_servers"]["angrid"]["required"] is True
        assert cfg["mcp_servers"]["angrid"]["cwd"] == str(config_module.PROJECT_ROOT)
        assert cfg["mcp_servers"]["angrid"]["tools"]["call_tool"]["approval_mode"] == "approve"
        assert cfg["sandbox_mode"] == "workspace-write"
    finally:
        runtime.close()


@pytest.mark.parametrize("profile", ["full", "voxel"])
def test_task_brief_mcp_exposes_catalog_without_experience_resources(profile):
    mcp = pytest.importorskip("mcp")
    from mcp.client.stdio import stdio_client

    async def check(port):
        params = mcp.StdioServerParameters(command=sys.executable, args=[
            "-m", "angrid.transport.mcp", "--url", f"http://127.0.0.1:{port}",
            "--tool-profile", profile, "--task-brief"])
        async with stdio_client(params) as streams, mcp.ClientSession(*streams) as client:
            init = await client.initialize()
            assert "literal catalog terms" in init.instructions
            assert "angrid://skills" not in init.instructions
            assert (await client.list_resources()).resources == []
            with pytest.raises(mcp.McpError, match="Unknown AnGrid resource"):
                await client.read_resource("angrid://skills/angrid-explore/experience")
            hits = await client.call_tool("search_tools", {"query": "geometry-measure-section"})
            assert [op["name"] for op in hits.structuredContent["tools"]] == ["geometry-measure-section"]
            for query, operation, read_only in (
                    ("预览拆分独立部件", "geometry-preview-split-components", True),
                    ("执行拆分独立部件", "geometry-split-components", False),
                    ("截取当前模型多视角截图", "capture_view", True),
                    ("用一个平面测量模型截面", "geometry-measure-section", True),
                    ("候选格排序", "geometry-prioritize-cell-regions", True)):
                hits = await client.call_tool("search_tools", {"query": query, "limit": 1})
                first, = hits.structuredContent["tools"]
                assert (first["name"], first["readOnlyHint"]) == (operation, read_only)
            for query in ("预览拆分独立部件", "preview split components", "候选格排序",
                          "distinguish a window from a picture frame"):
                hits = await client.call_tool("search_tools", {"query": query})
                assert hits.structuredContent["tools"]
                assert all(hit["readOnlyHint"] for hit in hits.structuredContent["tools"])
            combined = await client.call_tool("search_tools", {"query": "预览并提交拆分独立部件"})
            assert {"geometry-preview-split-components", "geometry-split-components"} <= {
                hit["name"] for hit in combined.structuredContent["tools"]}
            if profile == "voxel":
                for query, limit, diagnostics, operation in (
                        ("translate entity move geometry rigid body world translation", 10, False, "translate"),
                        ("move translate entity part by world displacement create geometry instance part separately",
                         20, False, "translate"),
                        ("mesh measure distance collision sweep rotate", 15, True, "motion-check-rotation"),
                        ("continuous collision trajectory sweep rotational collision indexed triangles",
                         20, False, "motion-check-rotation")):
                    matches = await client.call_tool("search_tools", {"query": query, "limit": limit,
                                                                      "include_diagnostics": diagnostics})
                    assert operation in [candidate["name"] for candidate in matches.structuredContent["tools"]]
            rocket_hits = await client.call_tool("search_tools", {"query": "launchpad"})
            assert rocket_hits.structuredContent["tools"] == []
            for query in ("发射台", "区分窗户和画框"):
                hits = await client.call_tool("search_tools", {"query": query})
                assert hits.structuredContent["tools"] == []

    with create_server() as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .01})
        thread.start()
        try:
            asyncio.run(check(server.server_port))
        finally:
            server.shutdown()
            thread.join()
