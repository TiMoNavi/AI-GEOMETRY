"""Check that an actual MCP client shares the HTTP workbench's editing position."""

import asyncio
import base64
from contextlib import asynccontextmanager
from importlib.util import find_spec
import json
from pathlib import Path
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from urllib.request import Request, urlopen

from angrid.history import replay
from angrid.server import create_server
from angrid.world import read_json


ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples" / "m1"


@asynccontextmanager
async def mcp_client(url, document=None):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    args = ["-m", "angrid.mcp", "--url", url]
    if document is not None:
        args.extend(["--document", document])
    params = StdioServerParameters(command=sys.executable, args=args, cwd=ROOT)
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()
        yield client


def call_http(url, tool, args, **envelope):
    request = Request(f"{url}/api/tools/call", headers={"Content-Type": "application/json"},
                      data=json.dumps({"tool": tool, "args": args, **envelope}).encode())
    with urlopen(request, timeout=5) as response:
        return json.load(response)


@unittest.skipUnless(find_spec("mcp"), "install the optional MCP SDK to exercise stdio")
class MCPAcceptance(unittest.TestCase):
    def start_server(self, record=None):
        server = create_server(record)
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}"

    def test_stdio_and_http_share_one_session(self):
        asyncio.run(self.exercise(self.start_server()))

    def test_stdio_clients_edit_different_files(self):
        url = self.start_server()
        def new_document(name):
            request = Request(f"{url}/api/documents", headers={"Content-Type": "application/json"},
                              data=json.dumps({"name": name}).encode())
            with urlopen(request, timeout=5) as response:
                return json.load(response)["document"]["id"]
        left, right = new_document("left"), new_document("right")

        async def exercise():
            async with mcp_client(url, left) as first, mcp_client(f"{url}/?document={right}") as second:
                async def generate(client, size):
                    state = (await client.call_tool("history_read", {"limit": 0})).structuredContent["state"]
                    reply = await client.call_tool("generate_stack", {
                        "size": size, "base_version": state["world_version"], "call_id": "same-id-in-each-file",
                        "session_id": state["session_id"], "expected_revision": state["revision"]})
                    self.assertFalse(reply.isError, reply.content)
                    return reply.structuredContent["state"]
                a, b = await asyncio.gather(generate(first, 2), generate(second, 3))
                self.assertNotEqual(a["session_id"], b["session_id"])
                snapshots = await asyncio.gather(first.call_tool("state_read", {}), second.call_tool("state_read", {}))
                self.assertEqual([len(r.structuredContent["result"]["world"]["entities"]) for r in snapshots], [8, 27])
                conflict = await second.call_tool("history_undo", {"session_id": a["session_id"],
                                                                    "expected_revision": b["revision"]})
                self.assertEqual(conflict.structuredContent["error_code"], "session_conflict")
        asyncio.run(exercise())

    def test_capture_returns_native_images_for_shared_editing_position(self):
        asyncio.run(self.compare_captures(self.start_server()))

    def test_stdio_import_places_an_asset_in_the_shared_http_world(self):
        empty = {"record_format": 1, "branch": "main",
                 "initial_world": read_json(EXAMPLES / "empty.json"), "steps": []}
        asyncio.run(self.import_cube(self.start_server(empty)))

    async def import_cube(self, url):
        async with mcp_client(url) as client:
            state = call_http(url, "history_read", {})["state"]
            imported = await client.call_tool("import_model", {
                "source_path": "GLTF/AI_Geometry_Input.glb", "part_ids": ["A002"], "voxel_size_m": 1,
                "expected_revision": state["revision"], "session_id": state["session_id"],
            })
            self.assertFalse(imported.isError, imported.content)
            ref = imported.structuredContent["result"]["asset_ref"]
            state = imported.structuredContent["state"]
            self.assertEqual(state["head"], 0)
            placed = await client.call_tool("instantiate_geometry_asset", {
                "entity_id": "mcp-cube", "asset_ref": ref, "translation_m": [2, 3, 4],
                "base_version": state["world_version"], "expected_revision": state["revision"],
                "session_id": state["session_id"],
            })
            self.assertFalse(placed.isError, placed.content)
            args = {"branch": "main", "step": 1}
            snapshot = await client.call_tool("state_read", args)
            self.assertFalse(snapshot.isError, snapshot.content)
            self.assertEqual(snapshot.structuredContent, call_http(url, "state_read", args))
            result = snapshot.structuredContent["result"]
            self.assertEqual(result["selection"], ["mcp-cube"])
            entity, = result["world"]["entities"]
            self.assertEqual(entity["geometry_ref"], ref)
            self.assertEqual(entity["translation_m"], [2, 3, 4])
            part, = result["geometry_assets"][ref]["parts"]
            self.assertEqual(part["part_id"], "A002")
            self.assertGreater(part["octree"]["occupied_cells"], 0)
            node_args = {"asset_ref": ref, "part_id": "A002", "depth": 0, "morton": 0}
            node = await client.call_tool("read_geometry_asset", node_args)
            self.assertFalse(node.isError, node.content)
            self.assertEqual(node.structuredContent, call_http(url, "read_geometry_asset", node_args))
            self.assertEqual(node.structuredContent["result"]["node"]["state"], "branch")
            self.assertEqual(len(node.structuredContent["result"]["children"]), 8)
            address = {"branch": "main", "step": 1, "entity_id": "mcp-cube",
                       "part_id": "A002", "depth": 0, "morton": 0}
            chosen = call_http(url, "set_region_focus", address, expected_revision=placed.structuredContent["state"]["revision"])
            shared = (await client.call_tool("read_region_focus", args)).structuredContent["result"]
            self.assertEqual(shared["focus"], chosen["result"]["focus"])
            child = next(c for c in shared["focus"]["children"] if c["stored"])
            narrowed = await client.call_tool("set_region_focus", {
                **address, "depth": child["depth"], "morton": child["morton"],
                "expected_revision": chosen["state"]["revision"], "request_branch": "main",
            })
            self.assertFalse(narrowed.isError, narrowed.content)
            region = narrowed.structuredContent["result"]["focus"]
            reread = call_http(url, "read_region_focus", args)
            self.assertEqual(reread["result"]["focus"], region)
            self.assertEqual(reread["state"]["head"], 1)
            self.assertEqual(reread["state"]["selection"], ["mcp-cube"])
            self.assertEqual(region["world_bounds_m"]["min"],
                             [p + t for p, t in zip(child["origin_m"], [2, 3, 4])])

    async def compare_captures(self, url):
        args = {"views": ["front", "isometric"], "width": 192, "height": 128}
        async with mcp_client(url) as client:
            async def capture():
                before = call_http(url, "history_read", {"include_record": True})
                http = call_http(url, "capture_view", args)
                reply = await client.call_tool("capture_view", args)
                self.assertFalse(reply.isError)
                self.assertEqual(reply.structuredContent["state"], before["state"])
                result = reply.structuredContent["result"]
                self.assertEqual((result["branch"], result["step"], result["world_version"]),
                                 ("main", before["state"]["head"], before["state"]["world_version"]))
                self.assertEqual([block.type for block in reply.content], ["image", "image", "text"])
                self.assertEqual([image["view"] for image in result["images"]], args["views"])
                pictures = []
                for i, meta in enumerate(result["images"]):
                    block = reply.content[i]
                    self.assertEqual(block.mimeType, "image/png")
                    raw = http["result"]["images"][i]
                    expected = {key: value for key, value in raw.items() if key != "data"}
                    self.assertEqual(meta, {**expected, "content_index": i})
                    self.assertEqual((meta["width"], meta["height"]), (192, 128))
                    self.assertTrue(meta["camera"])
                    self.assertNotIn(block.data, reply.content[-1].text)
                    picture = base64.b64decode(block.data, validate=True)
                    self.assertEqual(picture, base64.b64decode(raw["data"], validate=True))
                    self.assertEqual(picture[:8], bytes.fromhex("89504e470d0a1a0a"))
                    self.assertEqual(picture[12:16], b"IHDR")
                    self.assertEqual(struct.unpack(">II", picture[16:24]), (192, 128))
                    pictures.append(picture)
                self.assertNotEqual(pictures[0], pictures[1])
                self.assertEqual(call_http(url, "history_read", {"include_record": True}), before)
                query_args = {"branch": "main", "step": before["state"]["head"], "entity_id": "cube-0-0-0",
                              "point_m": [.125, .125, .125],
                              "query_options": {"epsilon_m": 1e-5, "max_cells": 3,
                                                "source_policy": "exact_v1_cube"}}
                measured = await client.call_tool("query_cube_clearance", {
                    **query_args, "request_branch": "main", "session_id": before["state"]["session_id"]})
                self.assertFalse(measured.isError)
                self.assertEqual(measured.structuredContent["result"]["interval_m"], [-.125, -.125])
                self.assertEqual(measured.structuredContent["result"]["query_options"]["max_cells"], 3)
                self.assertEqual(call_http(url, "history_read", {"include_record": True}), before)
                scene_measure = await client.call_tool("query_scene_distance", {
                    "branch": "main", "step": before["state"]["head"], "point_m": [.125, .125, .125],
                    "query_options": {"epsilon_m": 1e-5, "max_cells": 1},
                    "request_branch": "main", "session_id": before["state"]["session_id"],
                })
                self.assertFalse(scene_measure.isError)
                self.assertEqual(scene_measure.structuredContent["result"]["interval_m"], [0, 0])
                self.assertEqual(scene_measure.structuredContent["result"]["source_policy"], "exact_v1_cube")
                self.assertEqual(call_http(url, "history_read", {"include_record": True}), before)
                return pictures

            moved = await capture()
            undo = await client.call_tool("history_undo", {"expected_revision": 0})
            self.assertFalse(undo.isError)
            self.assertNotEqual((await capture())[0], moved[0])
            redo = await client.call_tool("history_redo", {"expected_revision": 1})
            self.assertFalse(redo.isError)
            self.assertEqual(await capture(), moved)
            bad_view = await client.call_tool("capture_view", {"views": ["unknown"]})
            self.assertTrue(bad_view.isError)
            self.assertEqual([block.type for block in bad_view.content], ["text"])
            self.assertEqual(bad_view.structuredContent["status"], "failed")

    async def exercise(self, url):
        async with mcp_client(url) as client:
            catalog = {tool.name: tool for tool in (await client.list_tools()).tools}
            with urlopen(f"{url}/api/tools") as response:
                definitions = {tool["name"]: tool for tool in json.load(response)["tools"]}
            self.assertEqual(set(catalog), set(definitions))
            protocol_fields = {"call_id", "request_branch", "tool_version", "session_id"}
            for name, tool in catalog.items():
                metadata = {key: definitions[name][key] for key in ("tool_version", "effect")}
                self.assertEqual(tool.meta["angrid"], metadata)
                self.assertTrue(protocol_fields <= tool.inputSchema["properties"].keys())
            self.assertIn("branch", catalog["history_switch"].inputSchema["required"])
            self.assertIn("expected_revision", catalog["history_undo"].inputSchema["required"])
            read = await client.call_tool("history_read", {"step": 3, "branch": "main", "request_branch": "main"})
            self.assertFalse(read.isError)
            observed = read.structuredContent["state"]
            absent = await client.call_tool("history_read", {"branch": "absent", "request_branch": "main"})
            self.assertTrue(absent.isError)
            self.assertEqual(absent.structuredContent["error_code"], "branch_conflict")
            self.assertEqual(absent.structuredContent["state"], observed)
            options = {"tool_version": 1, "call_id": "undo-1", "expected_revision": observed["revision"],
                       "session_id": observed["session_id"]}
            disconnected = await client.call_tool("history_undo", {**options, "session_id": "old-session"})
            self.assertTrue(disconnected.isError)
            self.assertEqual(disconnected.structuredContent["error_code"], "session_conflict")
            self.assertEqual(disconnected.structuredContent["state"], observed)
            undo = await client.call_tool("history_undo", {**options, "request_branch": "main"})
            self.assertFalse(undo.isError)
            self.assertEqual(undo.structuredContent["call_id"], "undo-1")
            self.assertEqual(undo.structuredContent["state"]["head"], 2)
            state = call_http(url, "history_read", {})["state"]
            self.assertEqual(state, undo.structuredContent["state"])
            conflict = await client.call_tool("history_redo", {"expected_revision": observed["revision"]})
            self.assertTrue(conflict.isError)
            self.assertEqual(conflict.structuredContent["state"], state)
            redo_options = {"call_id": "redo-1", "expected_revision": state["revision"]}
            redo = call_http(url, "history_redo", {}, branch="main", **redo_options)
            self.assertEqual(redo["state"]["head"], 3)
            self.assertEqual(call_http(url, "history_undo", {}, branch="main", **options), undo.structuredContent)
            retried = await client.call_tool("history_redo", {"request_branch": "main", **redo_options})
            self.assertFalse(retried.isError)
            self.assertEqual(retried.structuredContent, redo)
            changed = await client.call_tool("history_undo", {"request_branch": "main", **options,
                                                             "expected_revision": redo["state"]["revision"]})
            self.assertTrue(changed.isError)
            self.assertEqual(changed.structuredContent["error_code"], "call_id_conflict")
            self.assertEqual(call_http(url, "history_read", {})["state"], redo["state"])

    def test_cli_archive_matches_geometry_calls_through_stdio_and_http(self):
        with TemporaryDirectory() as temp:
            archive_path = Path(temp) / "cli.json"
            subprocess.run([sys.executable, "-m", "angrid", "demo", EXAMPLES / "empty.json", archive_path],
                           cwd=ROOT, capture_output=True, check=True)
            expected = read_json(archive_path)
        self.assertEqual(expected, read_json(EXAMPLES / "three_steps.json"))
        empty = {**expected, "steps": []}
        asyncio.run(self.compare_geometry(self.start_server(empty), self.start_server(empty), expected))

    async def compare_geometry(self, mcp_url, http_url, expected):
        async with mcp_client(mcp_url) as client:
            for step in expected["steps"]:
                name, args = step["tool"], step["args"]
                options = {"expected_revision": step["step"] - 1, "call_id": f"demo-{step['step']}",
                           "tool_version": 1, "source_message": step["source_message"]}
                reply = await client.call_tool(name, {**args, **options, "request_branch": "main"})
                self.assertFalse(reply.isError)
                http = call_http(http_url, name, args, branch="main", **options)
                self.assertEqual(http["status"], "ok")
                reference = {**step, "call_id": options["call_id"], "tool_version": 1}
                for result in (reply.structuredContent, http):
                    self.assertEqual(result["result"]["step"], reference)
                    self.assertEqual(result["state"]["selection"], step["selection_after"])
                    self.assertEqual(result["state"]["world_version"], step["version_after"])

            last_move = expected["steps"][-1]
            args = {**last_move["args"], "ids": [last_move["hit_ids"][0], "absent"],
                    "base_version": last_move["version_after"]}
            options = {"expected_revision": 3, "call_id": "invalid-target", "tool_version": 1,
                       "source_message": "移动一个有效方块和一个失效方块"}
            rejected = await client.call_tool("translate", {**args, **options, "request_branch": "main"})
            self.assertTrue(rejected.isError)
            http = call_http(http_url, "translate", args, branch="main", **options)
            response = rejected.structuredContent
            self.assertEqual(http["status"], "failed")
            self.assertEqual(http["error_code"], response["error_code"])
            self.assertEqual(response["error_code"], "invalid_arguments")
            self.assertIn("absent", response["error"])
            self.assertEqual(http["error"], response["error"])
            self.assertEqual(http["result"], response["result"])
            self.assertEqual(response["result"]["step"]["source_message"], options["source_message"])
            self.assertEqual(http["state"]["world_version"], response["state"]["world_version"])
            self.assertEqual(response["state"]["world_version"], last_move["version_after"])
            for url in (mcp_url, http_url):
                archive = call_http(url, "history_read", {"include_record": True})["result"]["record"]
                self.assertEqual(len(archive["steps"]), 4)
                self.assertEqual(replay(archive), replay(expected))
