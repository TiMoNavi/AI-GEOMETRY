"""Retain provider usage from the workbench's tool-free planning and review requests."""

import json
from threading import Lock
from unittest.mock import patch

from angrid.agent.structured_response import _RequestProgress


def capture_structured_usage(path):
    original = _RequestProgress.observe
    lock = Lock()

    def observe(progress, event, *, json_response=False):
        original(progress, event, json_response=json_response)
        if not isinstance(event, dict):
            return
        body = event if json_response else event.get("response") if event.get("type") == "response.completed" else None
        if not isinstance(body, dict) or not isinstance(body.get("usage"), dict):
            return
        usage = body["usage"]
        details = usage.get("input_tokens_details") or {}
        row = {**progress.fields["context"], "attempt": progress.fields["attempt"],
               "started_at": progress.fields["started_at"], "response_id": body.get("id"),
               "elapsed_ms": progress.elapsed(), "input_tokens": usage.get("input_tokens"),
               "cached_input_tokens": details.get("cached_tokens"), "output_tokens": usage.get("output_tokens"),
               "total_tokens": usage.get("total_tokens")}
        with lock, path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row) + "\n")

    return patch.object(_RequestProgress, "observe", observe)
