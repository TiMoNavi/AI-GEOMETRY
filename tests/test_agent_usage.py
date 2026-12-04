import io
import json
from unittest.mock import Mock
from uuid import uuid4

from angrid.agent.config import AgentConfig
from angrid.agent.runtime import AgentRuntime


def test_response_accounting_scopes_resumed_thread_and_partial_cancelled_turn(tmp_path, monkeypatch):
    """Replay the actual exec stdout/rollout pair, including resume into the same file."""
    home = tmp_path / "codex"
    thread = str(uuid4())
    path = home / "sessions" / "2026" / "12" / "01" / f"rollout-date-{thread}.jsonl"
    path.parent.mkdir(parents=True)
    config = AgentConfig("https://example.test", "test", "high", "")
    runtime = AgentRuntime(tmp_path, 8123)
    document = "a" * 32
    store = runtime._store(document)
    monkeypatch.setattr("angrid.agent.runtime.write_codex_config", lambda *args, **kw: home)
    monkeypatch.setattr("angrid.agent.runtime.subprocess_environment", lambda *args: {"CODEX_HOME": str(home)})

    def launch(*args, **kwargs):
        turn = trace
        records = [
            ("event_msg", {"type": "task_started", "turn_id": turn}),
            ("turn_context", {"turn_id": turn, "model": "recorded"}),
        ]
        for tag in ("one", "two", "two"):
            records.append(("token_usage_record", {"thread_id": thread, "turn_id": turn, "response_id": tag,
                "usage": {"input_tokens": 12, "cached_input_tokens": 8, "output_tokens": 1},
                "thread_token_usage": {"total_tokens": lifetime}}))
        records.append(("token_usage_record", {"thread_id": thread, "turn_id": "elsewhere",
            "response_id": "foreign", "usage": {"input_tokens": 999}}))
        with path.open("a", encoding="utf-8") as stream:
            for kind, data in records:
                stream.write(json.dumps({"type": kind, "payload": data}) + "\n")
            if cancelled:
                stream.write('{"type":')
        proc = Mock()
        messages = [{"type": "thread.started", "thread_id": thread}]
        if not cancelled:
            messages.append({"type": "turn.completed", "usage": {"input_tokens": 24, "output_tokens": 2}})
        proc.stdout = io.StringIO("\n".join(map(json.dumps, messages)))
        proc.wait.return_value = proc.poll.return_value = int(cancelled)
        return proc

    monkeypatch.setattr("angrid.agent.runtime.subprocess.Popen", launch)
    for trace, cancelled, lifetime in (("first", False, 26), ("resume", True, 52)):
        if cancelled:
            runtime._cancelled.add(document)
        store.start_turn(document, trace, model=config.model, reasoning_effort=config.reasoning_effort)
        runtime._run_turn(document, "read", trace, config, "codex")
        turn = store.session(document)["turns"][-1]
        assert turn["status"] == ("cancelled" if cancelled else "completed")
        assert turn["token_usage"]["total_tokens"] == 26
        assert turn["token_usage"]["source"] == "rollout_response_usage"
        assert turn["total_token_usage"] == {"total_tokens": lifetime}
        assert [s["model"] for s in turn["usage_samples"]] == ["recorded", "recorded"]


def test_total_only_stdout_is_labelled_without_inventing_request_samples(tmp_path, monkeypatch):
    document = "a" * 32
    config = AgentConfig("https://example.test", "test", "high", "")
    runtime = AgentRuntime(tmp_path, 8123)
    monkeypatch.setattr("angrid.agent.runtime.write_codex_config", lambda *args: None)
    monkeypatch.setattr("angrid.agent.runtime.subprocess_environment", lambda *args: {})
    process = Mock()
    process.wait.return_value = process.poll.return_value = 0
    process.stdout = [json.dumps({"type": "turn.completed", "usage": {"input_tokens": 62, "output_tokens": 3}})]
    monkeypatch.setattr("angrid.agent.runtime.subprocess.Popen", lambda *args, **kwargs: process)
    store = runtime._store(document)
    store.start_turn(document, "only", model=config.model, reasoning_effort=config.reasoning_effort)
    runtime._run_turn(document, "read", "only", config, "codex")
    turn, = store.session(document)["turns"]
    assert turn["token_usage"]["total_tokens"] == 65
    assert turn["token_usage"]["source"] == "turn.completed.usage"
    assert turn["usage_samples"] == [] and turn["total_token_usage"] is None
