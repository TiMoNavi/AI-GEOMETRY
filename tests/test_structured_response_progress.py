import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from angrid.agent.structured_response import TransientModelError, request_json, run_request
from angrid.agent import structured_response


CONFIG = SimpleNamespace(base_url="https://unit.test", api_key="fake-test-api-key")
PAYLOAD = {"input": "private-test-prompt"}
ANSWER = "private-test-output"


async def send(config, payload, timeout):
    return await request_json(config, payload, timeout, lambda data: data["output"][0]["content"][0]["text"])


def response_body():
    return {"status": "completed", "output": [
        {"type": "message", "content": [{"type": "output_text", "text": ANSWER}]}
    ]}


def mock_service(monkeypatch, handler):
    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient",
                        lambda **kw: original(transport=httpx.MockTransport(handler), **kw))


def stream_line(data):
    return ("data: " + json.dumps(data) + "\n\n").encode()


@pytest.mark.parametrize("stream", [True, False])
def test_records_only_milestones_and_counts_without_double_counting(monkeypatch, stream):
    body = response_body()
    lines = [
        {"type": "ping"}, {"type": "response.created"},
        {"type": "response.reasoning_summary_text.delta", "delta": "private-reasoning"},
        *({"type": "response.output_text.delta", "delta": char} for char in ANSWER),
        {"type": "response.output_text.done", "text": ANSWER},
        {"type": "response.completed", "response": body},
    ]
    def serve(request):
        if not stream:
            return httpx.Response(200, json=body)
        return httpx.Response(200, content=b"".join(stream_line(line) for line in lines),
                              headers={"content-type": "text/event-stream"})
    mock_service(monkeypatch, serve)
    events = []
    context = {"stage": "planning", "segment": "scope", "attempt": 2, "request_id": "task01", "prompt": PAYLOAD["input"]}
    assert run_request(send, CONFIG, PAYLOAD, 1, None, progress=events.append, request_context=context) == ANSWER
    assert [entry["event"] for entry in events] == ["sending", "headers", "first_event", "first_output", "completed"]
    last = events[-1]
    assert last["attempt"] == 1 and last["context"] == {key: context[key] for key in ("stage", "segment", "attempt", "request_id")}
    assert last["http_status"] == 200
    assert last["event_count"] == (len(lines) - 1 if stream else 1)
    assert last["output_chars"] == len(ANSWER)
    assert last["heartbeat_count"] == (1 if stream else 0)
    assert last["response_format"] == ("sse" if stream else "json")
    assert 0 <= last["sending_ms"] <= last["headers_ms"] <= last["first_event_ms"] <= last["first_output_ms"]
    assert last["first_event_ms"] <= last["last_event_ms"] <= last["elapsed_ms"]
    serialized = json.dumps(events)
    for sensitive in (CONFIG.api_key, PAYLOAD["input"], ANSWER, "private-reasoning"):
        assert sensitive not in serialized


def test_outer_deadline_keeps_last_progress_and_closes_stream(monkeypatch):
    class Incomplete(httpx.AsyncByteStream):
        closed = False

        async def __aiter__(self):
            yield stream_line({"type": "response.output_text.delta", "delta": ANSWER})
            yield b": keepalive\n\n"
            await asyncio.Event().wait()

        async def aclose(self):
            self.closed = True

    stream = Incomplete()
    mock_service(monkeypatch, lambda request: httpx.Response(200, stream=stream))
    monkeypatch.setattr(structured_response, "_PROGRESS_INTERVAL_S", .01)
    events = []
    with pytest.raises(TransientModelError, match="超时"):
        run_request(send, CONFIG, PAYLOAD, .15, None, progress=events.append)
    last = events[-1]
    assert last["event"] == "timeout" and last["reason"] == "deadline"
    assert last["last_event_ms"] is not None and last["output_chars"] == len(ANSWER)
    assert last["event_count"] == 1
    assert last["heartbeat_count"] == 1
    assert last["last_output_ms"] <= last["last_sse_ms"] <= last["elapsed_ms"]
    assert last["max_sse_gap_ms"] >= last["elapsed_ms"] - last["last_sse_ms"]
    snapshots = [entry for entry in events if entry["event"] == "progress"]
    assert snapshots and snapshots[-1]["output_chars"] == len(ANSWER)
    assert stream.closed
    assert "completed" not in [entry["event"] for entry in events]


def test_body_write_marks_only_the_post_request(monkeypatch):
    async def serve(request):
        trace = request.extensions["trace"]
        for method in (b"CONNECT", b"POST"):
            await trace("http11.send_request_body.started", {"request": SimpleNamespace(method=method)})
            await trace("http11.send_request_body.complete", {})
        return httpx.Response(200, json=response_body())

    mock_service(monkeypatch, serve)
    events = []
    assert run_request(send, CONFIG, PAYLOAD, 1, None, progress=events.append) == ANSWER
    assert [entry["event"] for entry in events[:3]] == ["sending", "body_sent", "headers"]
    assert 0 <= events[-1]["body_sent_ms"] <= events[-1]["headers_ms"]


def test_retry_starts_a_new_timeline_after_a_transport_timeout(monkeypatch):
    events = []
    calls = 0
    def serve(request):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ReadTimeout(CONFIG.api_key)
        return httpx.Response(200, json=response_body())
    mock_service(monkeypatch, serve)
    result = run_request(send, CONFIG, PAYLOAD, 1, None, retry_transient=True, progress=events.append)
    assert result == ANSWER
    first, second = ([event for event in events if event["attempt"] == n] for n in (1, 2))
    assert [event["event"] for event in first] == ["sending", "timeout"]
    assert first[-1]["reason"] == "transport" and first[-1]["headers_ms"] is None
    assert second[0]["last_event_ms"] is None and second[-1]["event"] == "completed"


def test_failures_and_cancellation_do_not_leak_content_or_change_return_behavior(monkeypatch):
    mock_service(monkeypatch, lambda request: httpx.Response(401, text=CONFIG.api_key))
    events = []
    with pytest.raises(ValueError, match="401"):
        run_request(send, CONFIG, PAYLOAD, 1, None, progress=events.append)
    assert events[-1]["event"] == "failed" and events[-1]["http_status"] == 401
    assert events[-1]["first_event_ms"] is None and CONFIG.api_key not in json.dumps(events)
    events.clear()
    with pytest.raises(InterruptedError):
        run_request(send, CONFIG, PAYLOAD, 1, lambda: True, progress=events.append)
    assert [event["event"] for event in events] == ["cancelled"]
    assert events[0]["sending_ms"] is None
    def fail_to_record(_event):
        raise OSError("diagnostic sink unavailable")
    with pytest.raises(ValueError, match="401"):
        run_request(send, CONFIG, PAYLOAD, 1, None, progress=fail_to_record)
