"""Invoke the same versioned, document-scoped tool catalog as the web workbench."""

import json
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4


class ProjectTools:
    def __init__(self, base_url, document_id, trace_id):
        self.endpoint = f"{base_url.rstrip('/')}/api/documents/{document_id}/tools"
        with urlopen(self.endpoint, timeout=15) as response:
            self.catalog = {entry["name"]: entry for entry in json.load(response)["tools"]}
        self.trace_id = trace_id
        self.executions = []
        self.state = {}
        self.call("history_read", {"limit": 0})

    def call(self, tool, args_dict=None, *, message=""):
        entry = self.catalog[tool]
        args = dict(args_dict or {})
        payload = {"tool": tool, "args": args, "source_message": message,
                   "tool_version": entry["tool_version"], "call_id": uuid4().hex}
        if self.state:
            payload["session_id"] = self.state["session_id"]
        if not entry["annotations"]["readOnlyHint"]:
            payload["expected_revision"] = self.state["revision"]
            if "base_version" in entry["inputSchema"]["required"]:
                args.setdefault("base_version", self.state["world_version"])
        request = Request(self.endpoint + "/call", json.dumps(payload, allow_nan=False).encode(),
                          {"Content-Type": "application/json", "X-AnGrid-Trace-Id": self.trace_id})
        try:
            response = urlopen(request, timeout=600)
        except HTTPError as exc:
            raise RuntimeError(f"{tool} HTTP {exc.code}: {exc.read().decode()[:500]}") from exc
        with response:
            reply = json.load(response)
            execution_id = response.headers.get("X-AnGrid-Execution-Id")
        if execution_id:
            self.executions.append((tool, execution_id))
        if "state" in reply:
            self.state = reply["state"]
        if reply.get("status") != "ok":
            raise RuntimeError(f"{tool}: {reply.get('error_code')} {reply.get('error')}")
        return reply["result"]
