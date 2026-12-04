"""Read provider-reported token counters from this Codex execution."""

import json
from pathlib import Path
from uuid import UUID


def token_usage(value):
    if not isinstance(value, dict):
        return None
    fields = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens",
              "output_tokens", "reasoning_output_tokens", "total_tokens")
    usage = {key: value[key] for key in fields if type(value.get(key)) is int and value[key] >= 0}
    if "total_tokens" not in usage and {"input_tokens", "output_tokens"} <= usage.keys():
        usage["total_tokens"] = usage["input_tokens"] + usage["output_tokens"]
    return usage or None


def rollout_path(home, thread_id):
    try:
        if not home or not thread_id or str(UUID(thread_id)) != thread_id:
            return None
        paths = list((Path(home) / "sessions").glob(f"*/*/*/rollout-*-{thread_id}.jsonl"))
        return paths[0] if len(paths) == 1 else None
    except (ValueError, OSError):
        return None


def rollout_offset(home, thread_id):
    """Do not attribute the old part of a resumed CLI thread to the new execution."""
    path = rollout_path(home, thread_id)
    if path is not None:
        try:
            return path.stat().st_size
        except OSError:
            pass
    return None


def rollout_usage(home, thread_id, offset):
    path = rollout_path(home, thread_id)
    if path is None or offset is None:
        return []
    turn_id = None
    seen = set()
    samples = []
    model = None
    try:
        with path.open("rb") as stream:
            stream.seek(offset)
            for line in stream:
                # Long tool payloads and messages do not carry accounting data.
                if not any(tag in line for tag in (b'"task_started"', b'"turn_context"', b'"token_usage_record"')):
                    continue
                try:
                    row = json.loads(line)
                except (UnicodeError, ValueError, RecursionError):
                    continue  # A killed process can leave a partial final line.
                if not isinstance(row, dict) or not isinstance(row.get("payload"), dict):
                    continue
                data = row["payload"]
                if row.get("type") == "event_msg" and data.get("type") == "task_started":
                    if turn_id is not None and turn_id != data.get("turn_id"):
                        break
                    turn_id = data.get("turn_id")
                if not turn_id or turn_id != data.get("turn_id"):
                    continue
                if row.get("type") == "turn_context":
                    model = data.get("model")
                if row.get("type") != "token_usage_record" or data.get("thread_id") != thread_id:
                    continue
                response = data.get("response_id")
                usage = token_usage(data.get("usage"))
                if not usage or not isinstance(response, str) or not response or response in seen:
                    continue
                seen.add(response)
                samples.append((model, usage, token_usage(data.get("thread_token_usage"))))
    except OSError:
        return []
    return samples
