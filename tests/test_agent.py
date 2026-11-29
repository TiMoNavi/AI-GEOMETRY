import json

import pytest

from angrid.agent.config import AgentConfig, load_config, subprocess_environment, write_codex_config
from angrid.agent.runtime import AgentRuntime
from angrid.agent.store import AgentStore, DEFAULT_PROJECT_SETTINGS


def test_project_settings_apply_import_default_and_minimum(tmp_path):
    store = AgentStore(tmp_path / "agent.sqlite3")

    assert store.project_settings("a" * 32) == DEFAULT_PROJECT_SETTINGS
    settings = store.update_project_settings("a" * 32, {
        "import_voxel_size_m": 0.02,
        "minimum_cell_size_m": 0.001,
    })

    assert settings == {"import_voxel_size_m": 0.02, "minimum_cell_size_m": 0.001}
    with pytest.raises(ValueError):
        store.update_project_settings("a" * 32, {
            "import_voxel_size_m": 0.0005,
            "minimum_cell_size_m": 0.001,
        })
    with pytest.raises(ValueError):
        store.update_project_settings("a" * 32, {
            "import_voxel_size_m": float("nan"),
            "minimum_cell_size_m": 0.001,
        })


def test_interrupted_agent_turn_is_recoverable(tmp_path):
    store = AgentStore(tmp_path / "agent.sqlite3")
    document_id = "b" * 32
    store.ensure(document_id)
    store.set_status(document_id, "running")

    store.mark_interrupted_sessions()
    state = store.session(document_id)

    assert state["status"] == "failed"
    assert "重启" in state["error"]
    assert state["events"][-1]["event_type"] == "interrupted"


def test_agent_session_keeps_full_recent_working_trace(tmp_path):
    store = AgentStore(tmp_path / "agent.sqlite3")
    document_id = "g" * 32
    for index in range(250):
        store.add_event(document_id, "assistant", "activity", f"activity {index}", "turn-250")

    events = store.session(document_id)["events"]

    assert len(events) == 250
    assert events[0]["content"] == "activity 0"
    assert events[-1]["content"] == "activity 249"


def test_replay_notes_are_trace_scoped_and_cursor_paginated(tmp_path):
    store = AgentStore(tmp_path / "agent.sqlite3")
    document_id = "h" * 32
    for index in range(3):
        store.add_event(document_id, "assistant", "progress", f"phase {index}", "turn-one")
    store.add_event(document_id, "assistant", "activity", "tool chatter", "turn-one")
    store.add_event(document_id, "assistant", "progress", "another task", "turn-two")

    first = store.replay_notes(document_id, "turn-one", limit=2)
    second = store.replay_notes(document_id, "turn-one", after=first["next_after"], limit=2)

    assert [event["content"] for event in first["events"]] == ["phase 0", "phase 1"]
    assert first["next_after"] == first["events"][-1]["id"]
    assert [event["content"] for event in second["events"]] == ["phase 2"]
    assert second["next_after"] is None


def test_voxel_prompt_uses_only_open_geometry_operations():
    import re
    from pathlib import Path

    from angrid.protocol.tool_profiles import VOXEL_TOOLS
    from angrid.protocol.tools import TOOL_REGISTRY

    prompt = AgentRuntime._prompt("检查两实体是否接触", "a" * 32, DEFAULT_PROJECT_SETTINGS)

    assert "本轮工具模式为 voxel" in prompt
    assert "geometry-measure-cell-clearance" in prompt
    assert "不能通过 HTTP、Python" in prompt
    assert "query_entity_relation" not in prompt
    assert "include_diagnostics=true" in prompt
    assert "装配配合按两轮组织" in prompt
    assert "这些语义名称先当作假设" in prompt
    assert "geometry-read-cell-surface" in prompt
    assert "仅展开仍影响结果的混合或边界分支" in prompt
    assert "返回零格只说明本次局部范围" in prompt
    assert "回执确认实际采用 Jev" in prompt
    assert "Jev 只提出待检区域，不测量高度、距离或角度" in prompt
    assert "先用覆盖目标区域的粗层实格判断范围" in prompt
    assert "空结果本身不能证明几何不存在" in prompt
    assert "沿原回执的 selection.regions 和同一快照递归细化" in prompt
    assert "不得用 linked_profiles、索引网格或参数化编辑替代后仍称为立方格完成" in prompt
    assert "也先用已有体素树定位目标区域和边界" in prompt
    assert "引用实际执行的测格回执，并列出尚未排除的范围或误差" in prompt
    assert "geometry-preview-split-components" in prompt
    assert "geometry-create-assembly" in prompt
    assert "geometry-select-cells" in prompt
    assert "selection.regions" in prompt
    assert "geometry-rotate" in prompt
    workflow = ".agents/skills/angrid-geometry/references/voxel-workflows.md"
    assert workflow in prompt
    guide = (Path(__file__).resolve().parents[1] / workflow).read_text(encoding="utf-8")
    words = set(re.findall(r"[a-zA-Z][a-zA-Z0-9_-]*", prompt + guide))
    assert not (words & (TOOL_REGISTRY.keys() - VOXEL_TOOLS))
    assert {"analyze_geometry_components", "geometry-inspect-surface-region"}.isdisjoint(VOXEL_TOOLS)


@pytest.mark.parametrize("brief", [None, {"task_statement": "识别局部结构", "task_constraints": "", "brief": {}}])
def test_voxel_recognition_uses_previous_observations_in_both_solver_entrypoints(brief):
    voxel = AgentRuntime._prompt("识别局部结构", "a" * 32, DEFAULT_PROJECT_SETTINGS, "voxel", task_brief=brief)
    full = AgentRuntime._prompt("识别局部结构", "a" * 32, DEFAULT_PROJECT_SETTINGS, "full", task_brief=brief)

    assert "从这次回执的 selection.regions" in voxel
    assert "在 source_message 写明上次观察到了什么、为何选这支" in voxel
    assert "geometry-prioritize-cell-regions（strategy=auto）" in voxel
    assert "geometry-preview-split-components" in voxel and "geometry-split-components" in voxel
    assert "已有独立对象就复用" in voxel
    assert "完成格定位后仍有未决范围" in voxel
    assert "从这次回执的 selection.regions" not in full


@pytest.mark.parametrize("brief", [None, {"task_statement": "验证各支撑面接触状态", "task_constraints": "", "brief": {}}])
@pytest.mark.parametrize("profile", ["voxel", "full"])
def test_solver_reports_each_requested_support_in_its_snapshot(brief, profile):
    prompt = AgentRuntime._prompt("核对支撑部位", "a" * 32, DEFAULT_PROJECT_SETTINGS, profile, task_brief=brief)
    assert "每个状态逐个核对" in prompt
    assert "每个部位的测量值、状态所在的工程快照及对应的实际工具回执" in prompt
    assert "其余部位缺证时逐项标为未核实" in prompt


def test_full_prompt_keeps_surface_fallback_after_cube_evidence():
    prompt = AgentRuntime._prompt("检查两实体是否接触", "a" * 32, DEFAULT_PROJECT_SETTINGS, "full")

    assert "立方格层级是共同的空间模型" in prompt
    assert "query_options.source_policy=adaptive_cells" in prompt
    assert "显式提供 triangle_budget 时必须同时提供 source_policy" in prompt
    assert "不要为普通查询逐格、逐面或逐页发起工具调用" in prompt
    assert "装配配合按两轮组织" in prompt
    assert "对象层与数据层分别处理" in prompt
    assert "复用回执中的 selection.regions 提高层级" in prompt
    assert "只有任务授权保存几何细化状态" in prompt
    assert "缓存命中、对象拆分和八叉树节点访问是不同的量" in prompt
    assert "include_diagnostics=true" in prompt
    assert "complete 只说明请求的遍历范围已完成" in prompt
    assert "格证据已确定阈值或达到所需精度时，直接回答" in prompt
    assert "同一快照、选区和参数已有成功回执时，复用" in prompt


@pytest.mark.parametrize(("profile", "workflow"), [
    ("voxel", "voxel-workflows.md"),
    ("full", "geometry-workflows.md"),
])
def test_agent_prompts_load_common_skill_and_project_findings(profile, workflow):
    prompt = AgentRuntime._prompt("继续检查工程", "a" * 32, DEFAULT_PROJECT_SETTINGS, profile)

    assert ".agents/skills/angrid-geometry/SKILL.md" in prompt
    assert f".agents/skills/angrid-geometry/references/{workflow}" in prompt
    assert "project-save-finding" in prompt
    assert "project-list-findings" in prompt
    assert "scan_scope=local" in prompt


def test_agent_events_keep_trace_ids_and_migrate_old_event_tables(tmp_path):
    path = tmp_path / "agent.sqlite3"
    import sqlite3
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE agent_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                document_id TEXT NOT NULL,
                role TEXT NOT NULL,
                event_type TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at REAL NOT NULL
            );
        """)
    store = AgentStore(path)
    store.add_event("d" * 32, "user", "message", "task", "turn-1")
    event = store.session("d" * 32)["events"][0]
    assert event["content"] == "task"
    assert event["trace_id"] == "turn-1"


def test_agent_activity_updates_started_row_when_the_tool_completes(tmp_path):
    store = AgentStore(tmp_path / "agent.sqlite3")
    document_id = "h" * 32

    store.upsert_activity(document_id, "开始：查询椅子与地板关系", "turn-1", "item-1")
    store.upsert_activity(document_id, "完成：查询椅子与地板关系 · 面接触", "turn-1", "item-1")

    events = store.session(document_id)["events"]
    assert len(events) == 1
    assert events[0]["content"] == "完成：查询椅子与地板关系 · 面接触"
    assert events[0]["trace_id"] == "turn-1"


def test_agent_activities_with_same_item_id_remain_separate_across_turns(tmp_path):
    store = AgentStore(tmp_path / "agent.sqlite3")
    document_id = "i" * 32

    store.upsert_activity(document_id, "完成：第一轮", "turn-1", "item-1")
    store.upsert_activity(document_id, "完成：第二轮", "turn-2", "item-1")

    events = store.session(document_id)["events"]
    assert [event["content"] for event in events] == ["完成：第一轮", "完成：第二轮"]


def test_agent_subprocess_receives_turn_trace_id(tmp_path, monkeypatch):
    monkeypatch.setattr("angrid.agent.config.PROJECT_ROOT", tmp_path)
    config = AgentConfig("https://example.test/v1", "model", "high", "secret-value")
    env = subprocess_environment("e" * 32, config, "turn-2")
    assert env["ANGRID_TRACE_ID"] == "turn-2"


def test_codex_config_is_project_bound_without_credentials(tmp_path, monkeypatch):
    monkeypatch.setattr("angrid.agent.config.PROJECT_ROOT", tmp_path)
    config = AgentConfig("https://example.test/v1", "model", "high", "secret-value")

    home = write_codex_config("c" * 32, config, 8123)
    contents = (home / "config.toml").read_text(encoding="utf-8")

    assert "http://127.0.0.1:8123/project/" + "c" * 32 in contents
    assert "secret-value" not in contents
    assert "wire_api = \"responses\"" in contents


def test_codex_mcp_config_binds_agent_turn_trace(tmp_path, monkeypatch):
    monkeypatch.setattr("angrid.agent.config.PROJECT_ROOT", tmp_path)
    config = AgentConfig("https://example.test/v1", "model", "high", "secret-value")
    home = write_codex_config("f" * 32, config, 8123, "agent-turn-3")
    contents = (home / "config.toml").read_text(encoding="utf-8")
    assert 'env = { "ANGRID_TRACE_ID" = "agent-turn-3" }' in contents


def test_profile_is_reloaded_for_new_and_resumed_turns(tmp_path, monkeypatch):
    import io
    from pathlib import Path
    from unittest.mock import Mock

    monkeypatch.setattr("angrid.agent.config.PROJECT_ROOT", tmp_path)
    path = tmp_path / "settings.json"
    data = {"provider": {"base_url": "https://example.test", "model": "test", "api_key": "test"}}
    document = "a" * 32
    runtime = AgentRuntime(tmp_path, 8123, config_path=path)
    store = runtime._store(document)
    launches = []

    def launch(command, **options):
        home = Path(options["env"]["CODEX_HOME"])
        line = next(s for s in (home / "config.toml").read_text("utf-8").splitlines() if s.startswith("args = "))
        args = json.loads(line.split(" = ", 1)[1])
        process = Mock()
        process.stdout = io.StringIO(json.dumps({"type": "thread.started", "thread_id": "thread-profile"}))
        process.poll.return_value = process.wait.return_value = 0
        launches.append((command, args, process))
        return process

    monkeypatch.setattr("angrid.agent.runtime.subprocess.Popen", launch)
    try:
        for i, expected in enumerate(("voxel", "full", "voxel")):
            if i:
                data["tool_profile"] = expected
            path.write_text(json.dumps(data), encoding="utf-8")
            config = load_config(path)
            trace = f"turn-{i}"
            store.start_turn(document, trace, model=config.model, reasoning_effort=config.reasoning_effort)
            runtime._run_turn(document, "查看当前模型", trace, config, "codex")
            command, args, process = launches[-1]
            assert args[-2:] == ["--tool-profile", expected]
            assert ("resume" in command) == bool(i)
            if i:
                assert command[-2] == "thread-profile"
            assert f"本轮工具模式为 {expected}" in process.stdin.write.call_args.args[0]
            assert runtime.get_state(document)["tool_profile"] == expected
        for invalid in (None, [], "all"):
            path.write_text(json.dumps({**data, "tool_profile": invalid}), encoding="utf-8")
            with pytest.raises(ValueError, match="tool_profile"):
                load_config(path)
    finally:
        runtime.close()


def test_codex_events_capture_tool_activity_and_messages():
    message = AgentRuntime._parse_event(json.dumps({
        "type": "item.completed",
        "item": {"type": "agent_message", "text": "Verified."},
    }))
    activity = AgentRuntime._parse_event(json.dumps({
        "type": "item.started",
        "item": {"type": "mcp_tool_call", "name": "import_model"},
    }))

    assert message == ("assistant", "Verified.")
    assert activity == ("activity", "开始：导入模型")


def test_mcp_activity_uses_call_intent_and_reports_geometry_result():
    started = AgentRuntime._parse_event(json.dumps({
        "type": "item.started",
        "item": {"id": "call-1", "type": "mcp_tool_call", "tool": "call_tool", "arguments": json.dumps({
            "name": "call_tool",
            "arguments": {
                "name": "query_entity_relation",
                "arguments": {
                    "entity_a_id": "room", "part_a_id": "C040",
                    "entity_b_id": "room", "part_b_id": "C001",
                    "source_message": "检查椅子 C040 与地板 C001 是否面接触。",
                },
            },
        })},
    }))
    completed = AgentRuntime._parse_event(json.dumps({
        "type": "item.completed",
        "item": {"id": "call-1", "type": "mcp_tool_call", "tool": "call_tool", "arguments": json.dumps({
            "name": "call_tool",
            "arguments": {
                "name": "query_entity_relation",
                "arguments": {
                    "entity_a_id": "room", "part_a_id": "C040",
                    "entity_b_id": "room", "part_b_id": "C001",
                    "source_message": "检查椅子 C040 与地板 C001 是否面接触。",
                },
            },
        }), "result": {"structuredContent": {"result": {
            "boundary_relation": "area", "interiors_overlap": False,
            "solid_relation": "touching", "boundary_complete": True,
        }}}},
    }))

    assert started == ("activity", "开始：检查椅子 C040 与地板 C001 是否面接触。", "call-1")
    assert completed == (
        "activity",
        "完成：检查椅子 C040 与地板 C001 是否面接触。 · 实体关系 接触 · "
        "边界关系 面 · 实体内部未重叠",
        "call-1",
    )


def test_mcp_activity_names_bounds_and_marks_incomplete_geometry_queries():
    bounds = AgentRuntime._parse_event(json.dumps({
        "type": "item.started",
        "item": {"type": "mcp_tool_call", "tool": "query_entity_bounds", "arguments": json.dumps({
            "name": "call_tool",
            "arguments": {"name": "query_entity_bounds", "arguments": {
                "entity_id": "A-sphere", "part_id": "A001",
                "source_message": "核对球体 A001 的源网格边界。",
            }},
        })},
    }))
    incomplete = AgentRuntime._parse_event(json.dumps({
        "type": "item.completed",
        "item": {"type": "mcp_tool_call", "tool": "call_tool", "arguments": json.dumps({
            "name": "call_tool",
            "arguments": {"name": "query_entity_relation", "arguments": {
                "source_message": "检查球与正方体的表面关系。",
            }},
        }), "result": {"structuredContent": {"result": {
            "boundary_complete": False, "stop_reason": "node_budget_reached",
        }}}},
    }))

    assert bounds == ("activity", "开始：核对球体 A001 的源网格边界。")
    assert incomplete == (
        "activity",
        "完成：检查球与正方体的表面关系。 · 边界判定未完成 · 停止原因 node_budget_reached",
    )


def test_mcp_activity_reports_swept_contact_and_overlap_intervals():
    event = AgentRuntime._parse_event(json.dumps({
        "type": "item.completed",
        "item": {"id": "sweep-1", "type": "mcp_tool_call", "tool": "call_tool", "arguments": json.dumps({
            "name": "call_tool",
            "arguments": {"name": "motion-check-rotation", "arguments": {
                "moving": [{"entity_id": "door", "part_id": "leaf"}],
                "obstacles": [{"entity_id": "room", "part_id": "chair"}],
                "source_message": "检查门扇旋转时是否穿入椅子。",
            }},
        }), "result": {"structuredContent": {"result": {
            "complete": True, "first_contact_deg": 35, "pivot_m": [0, 0, 0],
            "axis": [0, 0, 1], "reference_angle_deg": 45, "angle_range_deg": [0, 90],
            "contact_intervals_deg": [{"start_deg": 35, "end_deg": 90,
                                        "include_start": True, "include_end": True}],
            "overlap_intervals_deg": [{"start_deg": 60, "end_deg": 80,
                                        "include_start": False, "include_end": False}],
            "unresolved_intervals_deg": [],
            "pairs": [{"moving": {"entity_id": "door", "part_id": "leaf"},
                       "obstacle": {"entity_id": "room", "part_id": "chair"}, "complete": True,
                       "contact_intervals_deg": [{"start_deg": 35, "end_deg": 90,
                                                   "include_start": True, "include_end": True}],
                       "overlap_intervals_deg": [{"start_deg": 60, "end_deg": 80,
                                                   "include_start": False, "include_end": False}],
                       "unresolved_intervals_deg": []}],
        }}}},
    }))

    assert event == (
        "activity",
        "完成：检查门扇旋转时是否穿入椅子。 · 旋转范围内发生穿入 · 首次接触 35° · "
        "door/leaf 与 room/chair 穿入 (60°, 80°)",
        "sweep-1",
    )


def test_codex_commentary_and_token_count_events_are_parsed():
    progress = AgentRuntime._parse_event(json.dumps({
        "type": "item.updated",
        "item": {"id": "message-1", "type": "agent_message", "phase": "commentary",
                 "text": "我先检查球心位置。"},
    }))
    usage = AgentRuntime._parse_event(json.dumps({
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "turn_id": "codex-turn-1",
            "info": {
                "last_token_usage": {
                    "input_tokens": 12, "cached_input_tokens": 8,
                    "output_tokens": 3, "reasoning_output_tokens": 1, "total_tokens": 15,
                },
                "total_token_usage": {
                    "input_tokens": 112, "cached_input_tokens": 98,
                    "output_tokens": 23, "reasoning_output_tokens": 11, "total_tokens": 135,
                },
            },
        },
    }))

    assert progress == ("progress", "我先检查球心位置。", "message-1")
    assert usage == ("usage", {
        "request": {
            "input_tokens": 12, "cached_input_tokens": 8, "output_tokens": 3,
            "reasoning_output_tokens": 1, "total_tokens": 15,
        },
        "cumulative": {
            "input_tokens": 112, "cached_input_tokens": 98, "output_tokens": 23,
            "reasoning_output_tokens": 11, "total_tokens": 135,
        },
        "model": None,
    })


def test_agent_turn_persists_usage_samples_and_sums_request_usage(tmp_path):
    store = AgentStore(tmp_path / "agent.sqlite3")
    document_id = "j" * 32
    trace_id = "turn-usage"
    store.start_turn(document_id, trace_id, model="model-a", reasoning_effort="high")
    first = {"input_tokens": 10, "cached_input_tokens": 4, "output_tokens": 3, "total_tokens": 13}
    second = {"input_tokens": 7, "cached_input_tokens": 2, "output_tokens": 2, "total_tokens": 9}
    store.add_turn_usage_sample(document_id, trace_id, 0, "model-a", first,
                                {"input_tokens": 110, "output_tokens": 30, "total_tokens": 140})
    store.add_turn_usage_sample(document_id, trace_id, 1, "model-a", second,
                                {"input_tokens": 117, "output_tokens": 32, "total_tokens": 149})
    store.finish_turn(document_id, trace_id, status="completed", duration_ms=842, exit_code=0)

    turn = store.session(document_id)["turns"][0]

    assert turn["status"] == "completed"
    assert turn["duration_ms"] == 842
    assert turn["model"] == "model-a"
    assert turn["reasoning_effort"] == "high"
    assert turn["token_usage"] == {
        "input_tokens": 17, "cached_input_tokens": 6, "output_tokens": 5, "total_tokens": 22,
        "source": "sum_last_token_usage",
        "by_model": {"model-a": {
            "input_tokens": 17, "cached_input_tokens": 6, "output_tokens": 5, "total_tokens": 22,
        }},
    }
    assert turn["total_token_usage"] == {"input_tokens": 117, "output_tokens": 32, "total_tokens": 149}
    assert [sample["last_token_usage"] for sample in turn["usage_samples"]] == [first, second]


def test_progress_updates_do_not_replace_final_assistant_message(tmp_path):
    store = AgentStore(tmp_path / "agent.sqlite3")
    document_id = "k" * 32

    store.upsert_progress(document_id, "我正在读取模型。", "turn-1", "message-1")
    store.upsert_progress(document_id, "模型已载入，接下来测量。", "turn-1", "message-1")
    store.add_event(document_id, "assistant", "message", "最终结论。", "turn-1")

    events = store.session(document_id)["events"]

    assert [(event["event_type"], event["content"]) for event in events] == [
        ("progress", "模型已载入，接下来测量。"),
        ("message", "最终结论。"),
    ]
    assert events[0]["progress_item_id"] == "message-1"
    assert events[1]["progress_item_id"] is None


@pytest.mark.parametrize("status", ["failed", "cancelled"])
def test_agent_turn_persists_failed_and_cancelled_outcomes(tmp_path, status):
    store = AgentStore(tmp_path / "agent.sqlite3")
    document_id = "l" * 32
    trace_id = f"turn-{status}"
    store.start_turn(document_id, trace_id, model="model-a", reasoning_effort="medium")
    store.finish_turn(document_id, trace_id, status=status, duration_ms=1200,
                      error="stopped" if status == "cancelled" else "process failed", exit_code=1)

    turn = store.session(document_id)["turns"][0]
    assert turn["status"] == status
    assert turn["completed_at"] is not None
    assert turn["duration_ms"] == 1200
    assert turn["error"] is not None


def test_interrupted_agent_turn_is_marked_interrupted(tmp_path):
    store = AgentStore(tmp_path / "agent.sqlite3")
    document_id = "m" * 32
    store.start_turn(document_id, "turn-running", model="model-a", reasoning_effort="high")
    store.set_status(document_id, "running")

    store.mark_interrupted_sessions()

    turn = store.session(document_id)["turns"][0]
    assert turn["status"] == "interrupted"
    assert turn["completed_at"] is not None
    assert turn["duration_ms"] is not None
    assert "重启" in turn["error"]


def test_runtime_persists_progress_final_message_usage_and_completion(tmp_path, monkeypatch):
    import io
    from time import monotonic

    import angrid.agent.runtime as runtime_module

    document_id = "n" * 32
    trace_id = "turn-live"
    config = AgentConfig("https://example.test/v1", "model-a", "high", "secret")
    runtime = AgentRuntime(tmp_path, 8123)

    class FakeProcess:
        def __init__(self, *_args, **_kwargs):
            self.stdin = io.StringIO()
            self.stdout = iter([
                json.dumps({"type": "thread.started", "thread_id": "codex-thread-1"}),
                json.dumps({"type": "item.updated", "item": {
                    "id": "comment-1", "type": "agent_message", "phase": "commentary",
                    "text": "正在检查场景。",
                }}),
                json.dumps({"type": "item.completed", "item": {
                    "id": "comment-1", "type": "agent_message", "phase": "commentary",
                    "text": "场景检查完成，开始测量。",
                }}),
                json.dumps({"type": "token_count", "info": {
                    "last_token_usage": {"input_tokens": 10, "output_tokens": 3, "total_tokens": 13},
                    "total_token_usage": {"input_tokens": 110, "output_tokens": 33, "total_tokens": 143},
                }}),
                json.dumps({"type": "item.completed", "item": {
                    "id": "final-1", "type": "agent_message", "phase": "final_answer",
                    "text": "核验完成。",
                }}),
            ])

        def wait(self):
            return 0

        def poll(self):
            return 0

        def terminate(self):
            return None

        def kill(self):
            return None

    monkeypatch.setattr(runtime_module, "project_codex_home", lambda _document_id: tmp_path / "codex")
    monkeypatch.setattr(runtime_module, "write_codex_config", lambda *_args: tmp_path / "config.toml")
    monkeypatch.setattr(runtime_module, "subprocess_environment", lambda *_args: {})
    monkeypatch.setattr(runtime_module.subprocess, "Popen", FakeProcess)
    store = runtime._store(document_id)
    store.start_turn(document_id, trace_id, model=config.model, reasoning_effort=config.reasoning_effort)
    store.set_status(document_id, "running")

    runtime._run_turn(document_id, "check geometry", trace_id, config, "codex", monotonic() - 0.25)

    state = store.session(document_id)
    turn = state["turns"][0]
    progress = [event for event in state["events"] if event["event_type"] == "progress"]
    final = [event for event in state["events"] if event["event_type"] == "message"]
    assert len(progress) == 1
    assert progress[0]["content"] == "场景检查完成，开始测量。"
    assert final[0]["content"] == "核验完成。"
    assert turn["codex_thread_id"] == "codex-thread-1"
    assert turn["status"] == "completed"
    assert turn["exit_code"] == 0
    assert turn["duration_ms"] >= 250
    assert turn["token_usage"]["input_tokens"] == 10
    assert turn["token_usage"]["source"] == "sum_last_token_usage"
    assert turn["total_token_usage"] == {"input_tokens": 110, "output_tokens": 33, "total_tokens": 143}


@pytest.mark.parametrize(
    ("cancelled", "events", "return_code", "expected_status"),
    [
        (False, [{"type": "error", "message": "tool process failed"}], 1, "failed"),
        (False, [{"type": "error", "message": "Reconnecting... 1/5"}], 0, "failed"),
        (False, [{"type": "error", "message": "Reconnecting... 1/5"},
                 {"type": "item.completed", "item": {"type": "agent_message", "phase": "final_answer", "text": "完成"}},
                 {"type": "turn.completed"}], 0, "completed"),
        (False, [{"type": "error", "message": "Reconnecting... 1/5"},
                 {"type": "event_msg", "payload": {"type": "task_complete", "last_agent_message": "完成"}}],
         0, "completed"),
        (False, [{"type": "turn.failed", "error": {"message": "turn could not finish"}},
                 {"type": "turn.completed"}], 0, "failed"),
        (False, [{"type": "turn.completed"}], 1, "failed"),
        (True, [], 0, "cancelled"),
    ],
)
def test_runtime_persists_failed_and_cancelled_turns(
    tmp_path, monkeypatch, cancelled, events, return_code, expected_status
):
    import io

    import angrid.agent.runtime as runtime_module

    document_id = "o" * 32
    trace_id = f"turn-{expected_status}"
    config = AgentConfig("https://example.test/v1", "model-a", "medium", "secret")
    runtime = AgentRuntime(tmp_path, 8123)

    class FakeProcess:
        def __init__(self, *_args, **_kwargs):
            self.stdin = io.StringIO()
            self.stdout = iter(json.dumps(event) for event in events)

        def wait(self):
            return return_code

        def poll(self):
            return return_code

        def terminate(self):
            return None

        def kill(self):
            return None

    monkeypatch.setattr(runtime_module, "project_codex_home", lambda _document_id: tmp_path / "codex")
    monkeypatch.setattr(runtime_module, "write_codex_config", lambda *_args: tmp_path / "config.toml")
    monkeypatch.setattr(runtime_module, "subprocess_environment", lambda *_args: {})
    monkeypatch.setattr(runtime_module.subprocess, "Popen", FakeProcess)
    store = runtime._store(document_id)
    store.start_turn(document_id, trace_id, model=config.model, reasoning_effort=config.reasoning_effort)
    store.set_status(document_id, "running")
    if cancelled:
        runtime._cancelled.add(document_id)

    runtime._run_turn(document_id, "check geometry", trace_id, config, "codex")

    state = store.session(document_id)
    turn = state["turns"][0]
    assert turn["status"] == expected_status
    assert turn["completed_at"] is not None
    assert turn["duration_ms"] is not None
    assert state["status"] == ("failed" if expected_status == "failed" else "idle")
    if expected_status == "completed":
        assert turn["error"] is None
        assert [e["content"] for e in state["events"] if e["event_type"] == "message"] == ["完成"]
