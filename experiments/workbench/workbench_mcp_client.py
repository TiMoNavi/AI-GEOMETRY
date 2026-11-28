"""Run synchronous experiments in a persisted AnGrid project over stdio MCP."""

from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
import sys
from uuid import uuid4

from angrid.protocol.tools import AGENT_DIAGNOSTIC_TOOLS


@asynccontextmanager
async def _client(url, document_id, tool_profile):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    args = ["-m", "angrid.transport.mcp", "--url", url, "--document", document_id]
    if tool_profile is not None:
        args.extend(["--tool-profile", tool_profile])
    params = StdioServerParameters(command=sys.executable, cwd=Path(__file__).resolve().parents[2], args=args)
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()
        yield client


class _WorkbenchProject:
    def __init__(self, portal, client, trace_id, source_message, *, read_initial_state):
        self.portal, self.client, self.trace_id = portal, client, trace_id
        self.source_message = source_message
        self.state = {}
        if read_initial_state:
            reply = self.invoke("history_read", {"limit": 0})
            if reply["status"] != "ok":
                raise RuntimeError(reply)

    @property
    def head(self):
        return self.state["head"]

    @property
    def revision(self):
        return self.state["revision"]

    @property
    def world(self):
        return {"version": self.state["world_version"]}

    def invoke(self, name, args, expected_revision=None, source_message="", call_id=None):
        payload = dict(args, trace_id=self.trace_id, call_id=call_id or str(uuid4()))
        if self.state:
            payload["session_id"] = self.state["session_id"]
        if expected_revision is not None:
            payload["expected_revision"] = expected_revision
        if source_message or self.source_message:
            payload["source_message"] = source_message or self.source_message
        request = {"name": name, "arguments": payload}
        if name in AGENT_DIAGNOSTIC_TOOLS:
            request["include_diagnostics"] = True
        receipt = self.portal.call(self.client.call_tool, "call_tool", request)
        reply = receipt.structuredContent
        if not reply:
            raise RuntimeError(f"{name} returned no structured result: {receipt.content}")
        if "state" in reply:
            self.state = reply["state"]
        if reply["status"] == "ok" and name in ("model-export-geometry", "model-export-posed-glb"):
            result = reply["result"]
            result["content_base64"] = receipt.content[result.pop("content_index")].resource.blob
        return reply


@contextmanager
def open_project(url, document_id, trace_id, source_message="", *, read_initial_state=True, tool_profile=None):
    """Bind the session before editing, or obtain its state from the first observation."""
    from anyio.from_thread import start_blocking_portal

    with start_blocking_portal() as portal:
        with portal.wrap_async_context_manager(_client(url, document_id, tool_profile)) as client:
            yield _WorkbenchProject(portal, client, trace_id, source_message, read_initial_state=read_initial_state)
