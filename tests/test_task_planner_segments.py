import json
from dataclasses import replace

import pytest

from angrid.agent import planner
from angrid.agent.config import AgentConfig
from angrid.agent.structured_response import TransientModelError


CONFIG = AgentConfig("http://127.0.0.1/v1", "planner-model", "high", "unused")
TASK = "1. 保持 1 mm 容差。\n2. 验证最终快照。"
CONSTRAINTS = "参考方向和边界见附件。"
ATTACHMENTS = [{"name": "room.glb", "summary": {"source_sha256": "ab"}}]


def test_resume_saved_segments_after_failure_without_requesting_the_same_work(tmp_path, monkeypatch):
    path = tmp_path / "checkpoint.json"
    requests = []
    diagnostics = []
    fail_next_materials = [True]

    def send(sender, config, payload, timeout, cancelled, *, progress, request_context, retry_transient):
        segment = request_context["segment"]
        requests.append(segment)
        assert timeout == 31 and config is CONFIG
        assert payload["reasoning"] == {"effort": "high"}
        materials = payload["input"][0]["content"]
        assert json.loads(materials[0]["text"]) == {"task": TASK, "constraints": CONSTRAINTS}
        assert json.loads(materials[1]["text"])["summary"] == ATTACHMENTS[0]["summary"]
        progress({**request_context, "event": "sending"})
        if segment == "materials" and fail_next_materials:
            fail_next_materials.pop()
            raise ValueError("timeout")
        if segment == "steps":
            prior = json.loads(materials[2]["text"])["prior_plan_sections"]
            assert prior["tasks"] == ["tasks"] and "steps" not in prior
        return {field: [field] for field in payload["text"]["format"]["schema"]["required"]}

    monkeypatch.setattr(planner, "run_request", send)

    def run():
        return planner.run_task_planner(TASK, CONSTRAINTS, CONFIG, attachments=ATTACHMENTS, timeout_s=31,
                                        checkpoint=json.loads(path.read_text()) if path.exists() else None,
                                        save_checkpoint=lambda value: path.write_text(json.dumps(value)),
                                        on_diagnostic=diagnostics.append)

    with pytest.raises(ValueError, match="timeout"):
        run()
    assert list(json.loads(path.read_text())["completed"]) == ["scope"]
    assert list(run()) == list(planner.BRIEF_FIELDS)
    assert requests == ["scope", "materials", "materials", "steps"]
    assert [event["segment"] for event in diagnostics] == requests
    run()
    assert requests == ["scope", "materials", "materials", "steps"]


def test_checkpoint_requires_matching_source_material_and_valid_sections(monkeypatch):
    calls = []
    saved = []

    def send(sender, config, payload, timeout, cancelled, *, progress, request_context, retry_transient):
        calls.append(request_context["segment"])
        return {field: [field] for field in payload["text"]["format"]["schema"]["required"]}

    monkeypatch.setattr(planner, "run_request", send)
    options = {"attachments": ATTACHMENTS, "save_checkpoint": saved.append}
    planner.run_task_planner(TASK, CONSTRAINTS, CONFIG, **options)
    checkpoint = json.loads(json.dumps(saved[-1]))
    checkpoint["completed"]["materials"]["inputs"] = [" "]
    calls.clear()
    planner.run_task_planner(TASK, CONSTRAINTS, CONFIG, checkpoint=checkpoint, **options)
    assert calls == ["materials", "steps"]
    for task, constraints, attachments in [(TASK + "!", CONSTRAINTS, ATTACHMENTS),
                                            (TASK, CONSTRAINTS + "!", ATTACHMENTS),
                                            (TASK, CONSTRAINTS, [{"name": "room.glb", "summary": {"source_sha256": "ac"}}])]:
        calls.clear()
        planner.run_task_planner(task, constraints, CONFIG, attachments=attachments, checkpoint=saved[-1])
        assert calls == ["scope", "materials", "steps"]


def test_transient_failure_retries_only_current_segment(monkeypatch):
    requested = []

    async def request_section(config, payload, timeout):
        schema = payload["text"]["format"]
        segment = schema["name"].removeprefix("task_brief_")
        requested.append(segment)
        if requested == ["scope", "materials"]:
            raise TransientModelError("连接中断")
        return {field: [field] for field in schema["schema"]["required"]}

    monkeypatch.setattr(planner, "_request_brief", request_section)
    progress = []
    result = planner.run_task_planner(TASK, CONSTRAINTS, CONFIG, on_diagnostic=progress.append)
    assert set(result) == set(planner.BRIEF_FIELDS)
    assert requested == ["scope", "materials", "materials", "steps"]
    assert [e["attempt"] for e in progress if e["event"] == "completed"] == [1, 2, 1]


def test_replanning_after_a_pose_change_reads_new_snapshot_in_every_section(monkeypatch):
    snapshots, checkpoints = [], []

    def send(sender, config, payload, timeout, cancelled, *, request_context, **kwargs):
        items = [json.loads(item["text"]) for item in payload["input"][0]["content"]]
        snapshots.append(next(item["project_snapshot"] for item in items if "project_snapshot" in item))
        return {field: [field] for field in payload["text"]["format"]["schema"]["required"]}

    monkeypatch.setattr(planner, "run_request", send)
    first = {"branch": "main", "step": 1, "entities": [{"id": "part", "world_translation_m": [1, 0, 0]}]}
    moved = {"branch": "main", "step": 2, "entities": [{"id": "part", "world_translation_m": [2, 0, 0]}]}
    planner.run_task_planner(TASK, CONSTRAINTS, CONFIG, planning_scene=first, save_checkpoint=checkpoints.append)
    planner.run_task_planner(TASK, CONSTRAINTS, CONFIG, planning_scene=moved, checkpoint=checkpoints[-1])
    assert snapshots == [first] * 3 + [moved] * 3


def test_planning_guide_and_execution_mode_travel_with_the_request_and_checkpoint(monkeypatch, tmp_path):
    guide = tmp_path / "planning.md"
    guide.write_text("first guide", encoding="utf-8")
    monkeypatch.setattr(planner, "_PLANNING_GUIDE", guide)
    sent, saved = {}, []

    def send(sender, config, payload, timeout, cancelled, *, request_context, **kwargs):
        sent[request_context["segment"]] = payload
        return {field: [field] for field in payload["text"]["format"]["schema"]["required"]}

    monkeypatch.setattr(planner, "run_request", send)
    planner.run_task_planner(TASK, "", CONFIG, save_checkpoint=saved.append)
    assert all("voxel" in request["instructions"] for request in sent.values())
    assert "first guide" in sent["steps"]["instructions"]
    assert all(request["tools"] == [] for request in sent.values())

    sent.clear()
    full = replace(CONFIG, tool_profile="full")
    planner.run_task_planner(TASK, "", full, checkpoint=saved[-1], save_checkpoint=saved.append)
    assert list(sent) == ["scope", "materials", "steps"]
    assert all("full" in request["instructions"] for request in sent.values())

    sent.clear()
    guide.write_text("updated guide", encoding="utf-8")
    planner.run_task_planner(TASK, "", full, checkpoint=saved[-1])
    assert "updated guide" in sent["steps"]["instructions"]
    sent.clear()
    planner.run_task_planner(TASK, CONSTRAINTS, full, checkpoint=saved[-1], solution_guidance="OPTIONAL_METHOD")
    assert list(sent) == ["scope", "materials", "steps"]
    assert [key for key, payload in sent.items() if "OPTIONAL_METHOD" in str(payload)] == ["steps"]
