"""Exercise on-demand discovery and execution over the MCP stdio transport."""

import asyncio
import base64
from importlib.util import find_spec
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from angrid.transport.server import create_server
from tests.test_mcp import ROOT, call_http, call_operation, mcp_client


@unittest.skipUnless(find_spec("mcp"), "install the optional MCP SDK to exercise stdio")
class DiscoveryAcceptance(unittest.TestCase):
    def test_compact_catalog_shares_the_full_catalog_and_workbench(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        server = create_server(db_path=Path(directory.name) / "workbench.sqlite3")
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        asyncio.run(self.exercise(f"http://127.0.0.1:{server.server_port}"))

    async def exercise(self, url):
        async with mcp_client(url, profile="full") as client:
            public = {tool.name for tool in (await client.list_tools()).tools}
            self.assertEqual(public, {"search_tools", "describe_tool", "call_tool"})
            await self.verify_discovery(client)
            await self.verify_resources(client)
            await self.verify_workbench(client, url)

    async def verify_discovery(self, client):
        from angrid.protocol.tools import tool_definitions
        from mcp.types import Tool
        definitions = {tool["name"]: tool for tool in tool_definitions()}

        for query in ("geometry-measure-section", "测量截面"):
            search = await client.call_tool("search_tools", {"query": query, "limit": 1})
            self.assertFalse(search.isError, search.content)
            summary, = search.structuredContent["tools"]
            self.assertEqual(summary["name"], "geometry-measure-section")
            self.assertNotIn("inputSchema", summary)

        for name in ("geometry-measure-section", "translate", "create_project"):
            reply = await client.call_tool("describe_tool", {"name": name})
            self.assertFalse(reply.isError, reply.content)
            descriptor = reply.structuredContent
            self.assertIn("octree_usage", descriptor["_meta"]["angrid"])
            self.assertIn("tool_group", descriptor["_meta"]["angrid"])
            operation = Tool.model_validate(descriptor)
            expected = definitions[name]
            self.assertEqual(operation.name, name)
            self.assertEqual(operation.description, expected["description"])
            self.assertEqual(operation.meta["angrid"]["tool_version"], expected["tool_version"])
            self.assertEqual(operation.meta["angrid"]["octree_usage"], expected["octree_usage"])
            self.assertEqual(set(operation.inputSchema["required"]),
                             set(expected["inputSchema"]["required"]) | set(expected["required_envelope"]))
            self.assertIn("call_id", operation.inputSchema["properties"])
            if not expected["annotations"]["readOnlyHint"]:
                self.assertIn("expected_revision", operation.inputSchema["properties"])
            if name == "create_project":
                self.assertTrue({"call_id", "expected_revision"} <= set(operation.inputSchema["required"]))

        no_match = await client.call_tool("search_tools", {"query": "zzzxxyy"})
        self.assertFalse(no_match.isError, no_match.content)
        self.assertEqual(no_match.structuredContent["tools"], [])
        for name, args in (("search_tools", {"query": "", "limit": 2}),
                           ("search_tools", {"query": "section", "limit": 0}),
                           ("describe_tool", {"name": "missing-command"}),
                           ("call_tool", {"name": "missing-command", "arguments": {}}),
                           ("call_tool", {"name": "history_read", "arguments": []})):
            with self.subTest(name=name, args=args):
                self.assertTrue((await client.call_tool(name, args)).isError)

        hidden_search = await client.call_tool("search_tools", {"query": "geometry-observe-cells"})
        self.assertFalse(hidden_search.isError, hidden_search.content)
        self.assertNotIn("geometry-observe-cells",
                         [tool["name"] for tool in hidden_search.structuredContent["tools"]])
        diagnostic_search = await client.call_tool("search_tools", {
            "query": "geometry-observe-cells", "include_diagnostics": True,
        })
        self.assertFalse(diagnostic_search.isError, diagnostic_search.content)
        self.assertEqual(diagnostic_search.structuredContent["tools"][0]["name"], "geometry-observe-cells")

        hidden_description = await client.call_tool("describe_tool", {"name": "geometry-observe-cells"})
        self.assertTrue(hidden_description.isError)
        diagnostic_description = await client.call_tool("describe_tool", {
            "name": "geometry-observe-cells", "include_diagnostics": True,
        })
        self.assertFalse(diagnostic_description.isError, diagnostic_description.content)
        self.assertEqual(diagnostic_description.structuredContent["_meta"]["angrid"]["agent_visibility"],
                         "diagnostic")

        hidden_call = await client.call_tool("call_tool", {
            "name": "geometry-observe-cells", "arguments": {},
        })
        self.assertTrue(hidden_call.isError)
        enabled_call = await client.call_tool("call_tool", {
            "name": "geometry-observe-cells", "arguments": {}, "include_diagnostics": True,
        })
        self.assertTrue(enabled_call.isError)
        self.assertEqual(enabled_call.structuredContent["error_code"], "invalid_arguments")

        invalid_flag = await client.call_tool("describe_tool", {
            "name": "geometry-observe-cells", "include_diagnostics": "yes",
        })
        self.assertTrue(invalid_flag.isError)

    async def verify_resources(self, client):
        resources = {str(r.uri): r for r in (await client.list_resources()).resources}
        files = {
            "angrid-geometry": ".agents/skills/angrid-geometry/SKILL.md",
            "angrid-geometry/workflows": ".agents/skills/angrid-geometry/references/geometry-workflows.md",
            "angrid-explore": "docs/skill工具调用研究草案.md/SKILL.md",
            "angrid-explore/experience": "docs/skill工具调用研究草案.md/AI实现过程经历草案.md",
        }
        for name, path in files.items():
            resource = resources[f"angrid://skills/{name}"]
            content, = (await client.read_resource(resource.uri)).contents
            self.assertEqual(content.mimeType, "text/markdown")
            self.assertEqual(content.text, (ROOT / path).read_text(encoding="utf-8"))

    async def verify_workbench(self, client, url):
        async def invoke(name, /, **arguments):
            return await call_operation(client, name, arguments)

        initial = await invoke("history_read", limit=0)
        self.assertFalse(initial.isError, initial.content)
        initial_reply = dict(initial.structuredContent)
        self.assertRegex(initial_reply.pop("execution_id"), r"^[1-9][0-9]*$")
        self.assertEqual(initial_reply, call_http(url, "history_read", {"limit": 0}))
        state = initial.structuredContent["state"]
        envelope = {"expected_revision": state["revision"], "session_id": state["session_id"]}

        for name, args in (("history_undo", {"session_id": state["session_id"]}),
                           ("create_project", {"name": "Missing call ID", **envelope})):
            missing = await invoke(name, **args)
            self.assertTrue(missing.isError, missing.content)
        undo_args = {**envelope, "call_id": "discovery-undo", "trace_id": "undo-and-capture"}
        edited = await invoke("history_undo", **undo_args)
        self.assertFalse(edited.isError, edited.content)
        new_state = edited.structuredContent["state"]
        self.assertEqual(new_state["head"], state["head"] - 1)
        self.assertEqual(new_state["revision"], state["revision"] + 1)
        retry = await invoke("history_undo", **undo_args)
        self.assertFalse(retry.isError, retry.content)
        retried_reply, edited_reply = dict(retry.structuredContent), dict(edited.structuredContent)
        self.assertNotEqual(retried_reply.pop("execution_id"), edited_reply.pop("execution_id"))
        self.assertEqual(retried_reply, edited_reply)
        conflict = await invoke("history_undo", **{**undo_args, "call_id": "fresh-stale-undo"})
        self.assertTrue(conflict.isError, conflict.content)
        self.assertEqual(conflict.structuredContent["error_code"], "revision_conflict")
        self.assertEqual(call_http(url, "history_read", {"limit": 0})["state"], new_state)

        args = {"views": ["front"], "width": 64, "height": 64}
        capture = await invoke("capture_view", **args)
        self.assertFalse(capture.isError, capture.content)
        self.assertEqual([block.type for block in capture.content], ["image", "text"])
        self.assertEqual(capture.structuredContent["state"], new_state)
        image, = capture.structuredContent["result"]["images"]
        block = capture.content[image["content_index"]]
        self.assertNotIn("data", image)
        self.assertEqual(block.mimeType, "image/png")
        http_image, = call_http(url, "capture_view", args)["result"]["images"]
        self.assertEqual(block.data, http_image["data"])
        self.assertEqual(base64.b64decode(block.data, validate=True)[:8], bytes.fromhex("89504e470d0a1a0a"))
