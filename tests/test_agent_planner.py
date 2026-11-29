import asyncio
import json

import httpx
import pytest

from angrid.agent import planner
from angrid.agent.config import AgentConfig


CONFIG = AgentConfig("http://127.0.0.1/v1", "test-model", "low", "test-key")
BRIEF = {"tasks": ["检查共同边界"], "constraints": ["只读"], "inputs": ["几何模型"],
         "unknowns": [], "deliverables": ["检查记录"], "steps": ["定位两者的相邻边界。"]}


def test_planner_sends_only_task_material_and_receives_structured_brief(monkeypatch):
    def service(request):
        assert request.url.path == "/v1/responses"
        assert request.headers["Authorization"] == "Bearer test-key"
        payload = json.loads(request.content)
        assert payload["tools"] == [] and payload["store"] is False
        assert "previous_response_id" not in payload
        assert len(payload["input"]) == 1
        material = payload["input"][0]["content"]
        assert json.loads(material[0]["text"]) == {"task": "检查共同边界", "constraints": "只读"}
        assert json.loads(material[1]["text"]) == {"attachment": "sample.glb", "summary": {"mesh_count": 2}}
        assert json.loads(material[2]["text"]) == {"attachment": "view.png"}
        assert material[3] == {"type": "input_image", "image_url": "data:image/png;base64,eA=="}
        fields = payload["text"]["format"]["schema"]["required"]
        section = {field: BRIEF[field] for field in fields}
        result = {"type": "response.completed", "response": {"status": "completed", "output": [
            {"type": "message", "content": [{"type": "output_text", "text": json.dumps(section)}]}]}}
        return httpx.Response(200, text="data: " + json.dumps(result) + "\n\n")

    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(transport=httpx.MockTransport(service), **kwargs))
    attachments = [{"name": "sample.glb", "summary": {"mesh_count": 2}},
                   {"name": "view.png", "image_url": "data:image/png;base64,eA=="}]
    assert planner.run_task_planner("检查共同边界", "只读", CONFIG, attachments=attachments) == BRIEF


@pytest.mark.parametrize("invalid", [dict(BRIEF, steps=[]), dict(BRIEF, constraints="只读"),
                                     dict(BRIEF, inputs=[" "]), dict(BRIEF, unexpected="value")])
def test_invalid_brief_is_rejected(invalid):
    result = {"status": "completed", "output": [
        {"type": "message", "content": [{"type": "output_text", "text": json.dumps(invalid)}]}]}
    with pytest.raises(ValueError):
        planner._read_brief(result)


def test_cancellation_interrupts_provider_and_timeout_cleans_up(monkeypatch):
    active = []

    async def wait(config, payload, timeout_s):
        active.append(True)
        try:
            await asyncio.Event().wait()
        finally:
            active.pop()

    monkeypatch.setattr(planner, "_request_brief", wait)
    with pytest.raises(InterruptedError):
        planner.run_task_planner("test", "", CONFIG, cancelled=lambda: bool(active))
    assert not active
    with pytest.raises(ValueError, match="超时"):
        planner.run_task_planner("test", "", CONFIG, timeout_s=0.01)
    assert not active
