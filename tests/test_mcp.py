"""Check that an actual MCP client shares the HTTP workbench's editing position."""

import asyncio
import base64
from contextlib import asynccontextmanager
from importlib.util import find_spec
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch
from urllib.request import Request, urlopen

from angrid.persistence.records import replay
from angrid.transport.mcp import tool_endpoint
from angrid.transport.server import create_server
from angrid.core.world import read_json


ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples" / "m1"


@asynccontextmanager
async def mcp_client(url, document=None, env=None, *, profile=None, task_brief=False):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    args = ["-m", "angrid.transport.mcp", "--url", url]
    if document is not None:
        args.extend(["--document", document])
    if profile is not None:
        args.extend(["--tool-profile", profile])
    if task_brief:
        args.append("--task-brief")
    params = StdioServerParameters(command=sys.executable, args=args, cwd=ROOT, env=env)
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()
        yield client


async def call_operation(client, name, arguments, *, include_diagnostics=False):
    return await client.call_tool("call_tool", {
        "name": name, "arguments": arguments, "include_diagnostics": include_diagnostics,
    })


async def describe_operation(client, name, *, include_diagnostics=False):
    reply = await client.call_tool("describe_tool", {
        "name": name, "include_diagnostics": include_diagnostics,
    })
    if reply.isError:
        raise AssertionError(reply.content)
    from mcp.types import Tool
    return Tool.model_validate(reply.structuredContent)


def call_http(url, tool, args, **envelope):
    request = Request(f"{url}/api/tools/call", headers={"Content-Type": "application/json"},
                      data=json.dumps({"tool": tool, "args": args, **envelope}).encode())
    with urlopen(request, timeout=5) as response:
        return json.load(response)


@unittest.skipUnless(find_spec("mcp"), "install the optional MCP SDK to exercise stdio")
class MCPAcceptance(unittest.TestCase):
    def assert_same_operation_reply(self, mcp_reply, http_reply):
        # The two requests have separate journal entries. The HTTP transport puts its ID in a header.
        receipt = dict(mcp_reply)
        self.assertRegex(receipt.pop("execution_id"), r"^[1-9][0-9]*$")
        self.assertEqual(receipt, http_reply)

    def assert_same_measured_query(self, mcp_reply, http_reply):
        # Separate executions share a node and measurement cache; their I/O may differ.
        def geometric_reply(reply):
            result = dict(reply["result"])
            reads = result.pop("geometry_reads")
            triangles = result.pop("source_triangle_reads")
            self.assertEqual(triangles, reads["source_mesh_faces_loaded"])
            self.assertLessEqual(reads["indexed_node_db_reads"], reads["indexed_node_lookups"])
            return {**reply, "result": result}
        self.assert_same_operation_reply(geometric_reply(mcp_reply), geometric_reply(http_reply))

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

    def test_stdio_discovers_and_runs_public_cell_evidence_tools(self):
        async def exercise(url):
            async with mcp_client(url) as client:
                async def invoke(name, **arguments):
                    reply = await call_operation(client, name, arguments)
                    self.assertFalse(reply.isError, reply.content)
                    return reply.structuredContent

                state = (await invoke("history_read", limit=0))["state"]
                imported = await invoke("import_model", source_path="GLTF/AI_Geometry_Input.glb",
                                        part_ids=["A002"], voxel_size_m=.5, expected_revision=state["revision"])
                asset = imported["result"]["asset_ref"]
                state = (await invoke("instantiate_geometry_asset", base_version=imported["state"]["world_version"],
                                      expected_revision=imported["state"]["revision"], entity_id="cube",
                                      asset_ref=asset, translation_m=[0, 0, 0]))["state"]
                selection = {"entity_id": "cube", "part_id": "A002", "asset_ref": asset}
                sliced = await call_operation(client, "geometry-select-cells", {
                    "selection": selection, "slice_axis": "z", "slice_m": 1., "depth": 2, "format": "ascii",
                })
                self.assertFalse(sliced.isError, sliced.content)
                grid = sliced.structuredContent["result"]["ascii_slice"]
                self.assertGreater(grid["height"], 1)
                self.assertIn("\n".join(grid["rows"]), sliced.content[0].text)
                self.assertEqual(sliced.structuredContent["state"]["revision"], state["revision"])
                measured = (await invoke("geometry-measure-cells", selection=selection, max_nodes=65536,
                                         scan_scope="whole_volume", source_message="Measure the complete cube volume."))["result"]
                self.assertTrue(measured["traversal"]["complete"])
                self.assertEqual(measured["geometry_reads"]["source_blob_reads"], 0)
                queries = {
                    "geometry-check-cell-passage": {"selection": selection, "axis": "z",
                                                    "region": {"depth": 0, "morton": 0}},
                    "geometry-track-cell-layers": {"selection": selection, "axis": "z", "positions_m": [.5, 1.5]},
                    "geometry-compare-cell-material": {"left": selection, "right": selection},
                    "geometry-fit-cell-datum": {"selection": selection, "kind": "point"},
                    "geometry-measure-cell-datum-angle": {"left": selection, "right": selection},
                }
                for name, args in queries.items():
                    with self.subTest(operation=name):
                        described = await describe_operation(client, name)
                        self.assertTrue(described.annotations.readOnlyHint)
                        reply = await invoke(name, **args)
                        self.assertEqual(reply["state"]["revision"], state["revision"])
                        result = reply["result"]
                        self.assertEqual(result["source_triangle_reads"], 0)
                        self.assertEqual(result["geometry_reads"]["source_blob_reads"], 0)
                        self.assertGreater(result["geometry_reads"]["indexed_node_lookups"], 0)
                        self.assertEqual(result["world_version"], state["world_version"])
                        self.assertIn("status", result)
                desc = await describe_operation(client, "model-export-geometry")
                surface = desc.inputSchema["properties"]["surface"]
                self.assertEqual(surface["enum"], ["voxel", "indexed"])
                self.assertEqual(surface["default"], "voxel")
                for mode in ("auto", "exact", "source"):
                    rejected = await call_operation(client, "model-export-geometry",
                                                    {"entity_ids": ["cube"], "surface": mode},
                                                    include_diagnostics=True)
                    self.assertTrue(rejected.isError)
                exported = await invoke("model-export-geometry", entity_ids=["cube"])
                self.assertEqual(exported["result"]["surface"], "voxel")
                with urlopen(f"{url}/api/calls?order=asc", timeout=5) as response:
                    exports = [r for r in json.load(response)["calls"] if r["tool"] == "model-export-geometry"]
                self.assertEqual([r["args"]["surface"] for r in exports], ["voxel"])

        asyncio.run(exercise(self.start_server()))

    def test_default_profile_discovers_voxel_operations_and_blocks_legacy_calls(self):
        voxel_operations = (
            "geometry-select-cells", "geometry-group-cells", "geometry-combine-cells", "geometry-measure-cells",
            "geometry-prioritize-cell-regions",
            "geometry-align-cells", "geometry-measure-cell-clearance", "geometry-extrude-cells",
            "geometry-find-cell-sections", "geometry-compare-cell-footprints", "geometry-clip-cells",
            "geometry-measure-cell-footprint-distance", "geometry-check-cell-passage", "geometry-track-cell-layers",
            "geometry-compare-cell-material", "geometry-fit-cell-datum", "geometry-measure-cell-datum-angle",
            "motion-check-cell-rotation", "motion-check-cell-translation", "geometry-match-cell-features",
            "geometry-preview-split-components", "geometry-split-components",
        )
        url = self.start_server()
        legacy = "query_entity_relation"
        arguments = {"entity_a_id": "cube-0-0-0", "entity_b_id": "cube-1-0-0"}

        async def exercise():
            async with mcp_client(url) as client:
                for name in voxel_operations:
                    with self.subTest(operation=name):
                        search = await client.call_tool("search_tools", {"query": name, "limit": 1})
                        self.assertFalse(search.isError, search.content)
                        self.assertEqual([r["name"] for r in search.structuredContent["tools"]], [name])
                        self.assertEqual((await describe_operation(client, name)).name, name)
                for hidden in (legacy, "geometry-refine-region", "geometry-detach-surface-region",
                               "analyze_geometry_components", "geometry-inspect-surface-region"):
                    for diagnostics in (False, True):
                        options = {"include_diagnostics": diagnostics}
                        search = await client.call_tool("search_tools", {"query": hidden, **options})
                        self.assertFalse(search.isError, search.content)
                        self.assertEqual(search.structuredContent["tools"], [])
                        descriptor = await client.call_tool("describe_tool", {"name": hidden, **options})
                        self.assertTrue(descriptor.isError)
                        rejected = await call_operation(client, hidden, arguments, include_diagnostics=diagnostics)
                        self.assertTrue(rejected.isError)
                        self.assertIn("unavailable in the voxel tool profile", rejected.content[0].text)
                with urlopen(f"{url}/api/calls?order=asc", timeout=5) as response:
                    self.assertEqual(json.load(response)["calls"], [])
            async with mcp_client(url, profile="full") as full:
                for diagnostic_write in ("geometry-refine-region", "geometry-detach-surface-region"):
                    descriptor = await describe_operation(full, diagnostic_write, include_diagnostics=True)
                    self.assertFalse(descriptor.annotations.readOnlyHint)
                descriptor = await describe_operation(full, legacy)
                self.assertEqual(descriptor.name, legacy)
                actual = await call_operation(full, legacy, arguments)
                self.assertFalse(actual.isError, actual.content)
                self.assertEqual(actual.structuredContent["result"]["relation"], "contact")
            with urlopen(f"{url}/api/calls?order=asc", timeout=5) as response:
                self.assertEqual([r["tool"] for r in json.load(response)["calls"]], [legacy])

        asyncio.run(exercise())

    def test_agent_turn_trace_id_reaches_tool_call_log(self):
        url = self.start_server()

        async def exercise():
            with patch.dict("os.environ", {"ANGRID_TRACE_ID": "agent-turn-test"}):
                async with mcp_client(url, env=os.environ.copy()) as client:
                    reply = await call_operation(client, "history_read", {
                        "limit": 0, "trace_id": "agent-provided-task-id"})
                    self.assertFalse(reply.isError, reply.content)
            request = Request(f"{url}/api/calls?trace_id=agent-turn-test&order=asc")
            with urlopen(request, timeout=5) as response:
                calls = json.load(response)["calls"]
            self.assertEqual([call["tool"] for call in calls], ["history_read"])
            manual = Request(f"{url}/api/calls?trace_id=agent-provided-task-id&order=asc")
            with urlopen(manual, timeout=5) as response:
                self.assertEqual(json.load(response)["calls"], [])

        asyncio.run(exercise())

    def test_voxel_profile_uses_remote_availability_and_diagnostic_visibility_for_direct_calls(self):
        from angrid.protocol.tools import tool_definitions

        url = self.start_server()
        listed = {d["name"]: d for d in tool_definitions()}
        # The running editor advertises a formerly ordinary read as diagnostic and omits a known operation.
        diagnostic = {**listed["state_read"], "agent_visibility": "diagnostic"}
        legacy_sweep = listed["motion-check-rotation"]
        legacy_sweep["inputSchema"]["properties"].pop("surface_policy")
        fake_catalog = [diagnostic, listed["history_read"], legacy_sweep]

        async def exercise():
            async with mcp_client(url) as client:
                for name in ("geometry-select-cells", "state_read", "motion-check-rotation"):
                    search = await client.call_tool("search_tools", {"query": name})
                    self.assertEqual(search.structuredContent["tools"], [])
                    for op, extra in (("describe_tool", {}), ("call_tool", {"arguments": {}})):
                        result = await client.call_tool(op, {"name": name, **extra})
                        self.assertTrue(result.isError)
                missing = await call_operation(client, "geometry-select-cells", {}, include_diagnostics=True)
                self.assertTrue(missing.isError)
                state = await call_operation(client, "state_read", {}, include_diagnostics=True)
                self.assertFalse(state.isError, state.content)
                history = await call_operation(client, "history_read", {"limit": 0})
                self.assertFalse(history.isError, history.content)
            with urlopen(f"{url}/api/calls?order=asc", timeout=5) as response:
                self.assertEqual([row["tool"] for row in json.load(response)["calls"]], ["state_read", "history_read"])

        with patch("angrid.transport.server.tool_definitions", return_value=fake_catalog) as catalog:
            asyncio.run(exercise())
            self.assertEqual(catalog.call_count, 1)

    def test_budgeted_cell_queries_declare_disjoint_start_and_resume_schemas(self):
        from angrid.protocol.tools import tool_definitions

        definitions = {item["name"]: item for item in tool_definitions()}
        start_fields = {
            "geometry-bound-cell-volume": {"selection", "tolerance_m3"},
            "geometry-measure-cell-clearance": {"moving", "fixed"},
            "motion-check-cell-rotation": {"moving", "obstacles", "axis", "pivot_m", "angle_range_deg"},
        }
        for name, required in start_fields.items():
            with self.subTest(name=name):
                branches = definitions[name]["inputSchema"]["oneOf"]
                self.assertEqual(len(branches), 2)
                start, resume = branches
                self.assertTrue(required <= set(start["required"]))
                self.assertEqual(start["not"], {"required": ["continuation_ref"]})
                self.assertEqual(resume["required"], ["continuation_ref"])
                forbidden = {tuple(item["required"]) for item in resume["not"]["anyOf"]}
                self.assertTrue(required <= {fields[0] for fields in forbidden})
                if name == "motion-check-cell-rotation":
                    self.assertIn(("angular_tolerance_deg",), forbidden)
                    self.assertIn(("max_nodes",), forbidden)
                    self.assertNotIn(("focus_angle_deg",), forbidden)

    def test_skill_resources_are_discoverable_and_match_project_files(self):
        async def verify():
            async with mcp_client(self.start_server(), profile="full") as client:
                resources = {str(item.uri): item for item in (await client.list_resources()).resources}
                for suffix, relative in (("angrid-geometry", ".agents/skills/angrid-geometry/SKILL.md"),
                                         ("angrid-explore", "docs/skill工具调用研究草案.md/SKILL.md"),
                                         ("angrid-explore/experience", "docs/skill工具调用研究草案.md/AI实现过程经历草案.md")):
                    resource = resources[f"angrid://skills/{suffix}"]
                    content, = (await client.read_resource(resource.uri)).contents
                    self.assertEqual(resource.mimeType, "text/markdown")
                    self.assertEqual(content.mimeType, resource.mimeType)
                    self.assertEqual(content.text, (ROOT / relative).read_text(encoding="utf-8"))
        asyncio.run(verify())

    def test_native_mesh_resource_matches_http_snapshot(self):
        url = self.start_server()
        generated = call_http(url, "geometry-create-plate", {}, expected_revision=0)
        state = generated["state"]
        added = call_http(url, "instantiate_geometry_asset",
                          {"entity_id": "plate", "base_version": state["world_version"],
                           "asset_ref": generated["result"]["asset_ref"], "translation_m": [0, 0, 0]},
                          expected_revision=state["revision"])
        args = {"entity_ids": ["plate"], "surface": "exact", "step": added["state"]["head"]}
        expected = call_http(url, "model-export-geometry", args)["result"]

        async def verify():
            async with mcp_client(url, profile="full") as client:
                reply = await call_operation(client, "model-export-geometry", args)
                self.assertFalse(reply.isError)
                actual = reply.structuredContent["result"]
                resource = reply.content[actual["content_index"]].resource
                self.assertIn(f"Execution ID: {reply.structuredContent['execution_id']}.", reply.content[-1].text)
                self.assertEqual(resource.mimeType, "model/gltf-binary")
                self.assertEqual(resource.blob, expected["content_base64"])
                self.assertEqual(base64.b64decode(resource.blob)[:4], b"glTF")
                self.assertEqual(actual["world_version"], added["state"]["world_version"])
        asyncio.run(verify())

    def test_stdio_clients_edit_different_files(self):
        url = self.start_server()
        def new_document(name):
            request = Request(f"{url}/api/documents", headers={"Content-Type": "application/json"},
                              data=json.dumps({"name": name}).encode())
            with urlopen(request, timeout=5) as response:
                return json.load(response)["document"]["id"]
        left, right = new_document("left"), new_document("right")

        async def exercise():
            async with mcp_client(url, left) as first, mcp_client(f"{url}/project/{right}/") as second:
                async def generate(client, size):
                    state = (await call_operation(client, "history_read", {"limit": 0})).structuredContent["state"]
                    reply = await call_operation(client, "generate_stack", {
                        "size": size, "base_version": state["world_version"], "call_id": "same-id-in-each-file",
                        "session_id": state["session_id"], "expected_revision": state["revision"]})
                    self.assertFalse(reply.isError, reply.content)
                    return reply.structuredContent["state"]
                a, b = await asyncio.gather(generate(first, 2), generate(second, 3))
                self.assertNotEqual(a["session_id"], b["session_id"])
                snapshots = await asyncio.gather(call_operation(first, "state_read", {}),
                                                 call_operation(second, "state_read", {}))
                self.assertEqual([len(r.structuredContent["result"]["world"]["entities"]) for r in snapshots], [8, 27])
                conflict = await call_operation(second, "history_undo", {"session_id": a["session_id"],
                                                                    "expected_revision": b["revision"]})
                self.assertEqual(conflict.structuredContent["error_code"], "session_conflict")
        asyncio.run(exercise())

    def test_mcp_resolves_project_path_and_legacy_query_links(self):
        base = "http://127.0.0.1:5173"
        document = "0123456789abcdef0123456789abcdef"
        endpoint = f"{base}/api/documents/{document}/tools"
        self.assertEqual(tool_endpoint(f"{base}/project/{document}/"), endpoint)
        self.assertEqual(tool_endpoint(f"{base}/?document={document}"), endpoint)
        self.assertEqual(tool_endpoint(f"{base}/project/default/"), f"{base}/api/tools")
        with self.assertRaises(ValueError):
            tool_endpoint(f"{base}/project/{document}/", "default")

    def test_stdio_exposes_standard_project_creation_tools(self):
        url = self.start_server()

        async def exercise():
            async with mcp_client(url) as client:
                public = {tool.name for tool in (await client.list_tools()).tools}
                self.assertEqual(public, {"search_tools", "describe_tool", "call_tool"})
                catalog = {name: await describe_operation(client, name)
                           for name in ("create_project", "branch_project")}
                source = (await call_operation(client, "history_read", {"limit": 0})).structuredContent["state"]
                for name in ("create_project", "branch_project"):
                    self.assertIn("call_id", catalog[name].inputSchema["required"])
                    missing = await call_operation(client, name, {"name": "project", "expected_revision": source["revision"]})
                    self.assertTrue(missing.isError)
                    self.assertEqual(missing.structuredContent["error_code"], "invalid_request")
                create = await call_operation(client, "create_project", {
                    "name": "MCP 空工程", "session_id": source["session_id"],
                    "expected_revision": source["revision"], "call_id": "mcp-create-project",
                })
                self.assertFalse(create.isError, create.content)
                created_id = create.structuredContent["result"]["document"]["id"]
                self.assertTrue(catalog["create_project"].inputSchema["properties"]["name"])

                branch = await call_operation(client, "branch_project", {
                    "name": "MCP 第二步分支", "source_branch": "main", "step": 2,
                    "session_id": source["session_id"], "expected_revision": source["revision"],
                    "call_id": "mcp-branch-project",
                })
                self.assertFalse(branch.isError, branch.content)
                branch_id = branch.structuredContent["result"]["document"]["id"]
                async with mcp_client(url, branch_id) as branch_client:
                    branched = (await call_operation(branch_client, "history_read", {"limit": 0})).structuredContent
                self.assertEqual((branched["state"]["head"], branched["state"]["tip"]), (2, 3))
                async with mcp_client(url, created_id) as created_client:
                    empty = (await call_operation(created_client, "history_read", {"limit": 0})).structuredContent
                self.assertEqual((empty["state"]["head"], empty["state"]["tip"]), (0, 0))

        asyncio.run(exercise())

    def test_bound_stdio_edits_and_verifies_only_its_own_working_copies(self):
        from angrid.agent.project_evidence import collect_project_evidence
        from tests.test_documents import serve

        async def exercise(server, project):
            url = f"http://127.0.0.1:{server.server_port}"
            first, repair = "copy-first", "copy-repair"
            env = {"ANGRID_TRACE_ID": first}

            async def scoped(client, tool, child, **args):
                return await client.call_tool("call_tool", {"name": tool, "working_copy_id": child, "arguments": args})

            async with mcp_client(url, project, env=env, profile="voxel", task_brief=True) as client:
                matches = await client.call_tool("search_tools", {"query": "branch_project"})
                self.assertIn("working_copy_id", matches.structuredContent["tools"][0]["description"])
                original = (await call_operation(client, "history_read", {"limit": 0})).structuredContent["state"]
                fork_args = {"name": "Experiment", "call_id": "fork", "session_id": original["session_id"],
                             "expected_revision": original["revision"]}
                fork, retry = await asyncio.gather(*(call_operation(client, "branch_project", fork_args) for _ in range(2)))
                self.assertFalse(fork.isError, fork.content)
                result = fork.structuredContent["result"]
                self.assertEqual(retry.structuredContent["result"], result)
                child = result["document"]["id"]
                cursor = await client.call_tool("call_tool", result["next_call"])
                self.assertFalse(cursor.isError, cursor.content)
                self.assertEqual(cursor.structuredContent["working_copy_id"], child)
                state = cursor.structuredContent["state"]
                self.assertNotEqual(state["session_id"], original["session_id"])
                wrong = await scoped(client, "geometry-create-plate", child, session_id=original["session_id"],
                                     expected_revision=state["revision"])
                self.assertEqual(wrong.structuredContent["error_code"], "session_conflict")
                plate = await scoped(client, "geometry-create-plate", child, session_id=state["session_id"],
                                     expected_revision=state["revision"])
                self.assertFalse(plate.isError, plate.content)
                state = plate.structuredContent["state"]
                edit = {"asset_ref": plate.structuredContent["result"]["asset_ref"], "entity_id": "copy-plate",
                        "translation_m": [0, 0, 0], "base_version": state["world_version"],
                        "expected_revision": state["revision"], "session_id": state["session_id"], "call_id": "place"}
                placed, replay = await asyncio.gather(*(scoped(client, "instantiate_geometry_asset", child, **edit)
                                                        for _ in range(2)))
                self.assertFalse(placed.isError, placed.content)
                state = placed.structuredContent["state"]
                self.assertEqual(replay.structuredContent["state"], state)
                root_state, child_state = await asyncio.gather(call_operation(client, "state_read", {}),
                                                               scoped(client, "state_read", child))
                self.assertEqual(root_state.structuredContent["state"], original)
                self.assertEqual(child_state.structuredContent["working_copy_id"], child)
                self.assertEqual(child_state.structuredContent["result"]["world"]["entities"][0]["id"], "copy-plate")
                nested = await scoped(client, "branch_project", child, name="Nested", call_id="fork",
                                      session_id=state["session_id"], expected_revision=state["revision"])
                self.assertFalse(nested.isError, nested.content)
                read_nested = await client.call_tool("call_tool", nested.structuredContent["result"]["next_call"])
                self.assertFalse(read_nested.isError, read_nested.content)

            async with mcp_client(url, project, profile="voxel") as unrelated:
                denied = await scoped(unrelated, "state_read", child, trace_id=first)
                self.assertTrue(denied.isError, denied.content)
            with self.subTest("fresh adapter for same solver attempt"):
                async with mcp_client(url, project, env=env, profile="voxel") as resumed:
                    self.assertFalse((await scoped(resumed, "state_read", child)).isError)

            server.agent._store(project).save_verification(project, {"run_id": first, "active_trace_id": repair,
                                                                       "status": "revising", "rounds": []})
            async with mcp_client(url, project, env={"ANGRID_TRACE_ID": repair}, profile="voxel") as revision:
                checked = await scoped(revision, "geometry-locate-bounds", child, entity_id="copy-plate", part_id="plate")
                self.assertFalse(checked.isError, checked.content)
                denied = await scoped(revision, "state_read", server.documents.create("Unrelated")["id"])
                self.assertTrue(denied.isError, denied.content)
            evidence = collect_project_evidence(server.documents, server.calls, project, [first, repair])
            self.assertEqual(set(evidence["project_heads"]), {project, child, nested.structuredContent["result"]["document"]["id"]})
            self.assertEqual(evidence["records"]["call:" + checked.structuredContent["execution_id"]]["document_id"], child)
            self.assertEqual(evidence["project_heads"][project]["head"], original["head"])

        with TemporaryDirectory() as tmp, serve(Path(tmp) / "workspace.db") as server:
            project = server.documents.create("Original")["id"]
            asyncio.run(exercise(server, project))

    def test_capture_returns_native_images_for_shared_editing_position(self):
        asyncio.run(self.compare_captures(self.start_server()))

    def test_stdio_import_places_an_asset_in_the_shared_http_world(self):
        empty = {"record_format": 1, "branch": "main",
                 "initial_world": read_json(EXAMPLES / "empty.json"), "steps": []}
        asyncio.run(self.import_cube(self.start_server(empty)))

    async def import_cube(self, url):
        async with mcp_client(url, profile="full") as client:
            state = call_http(url, "history_read", {})["state"]
            imported = await call_operation(client, "import_model", {
                "source_path": "GLTF/AI_Geometry_Input.glb", "part_ids": ["A002"], "voxel_size_m": 1,
                "expected_revision": state["revision"], "session_id": state["session_id"],
            })
            self.assertFalse(imported.isError, imported.content)
            ref = imported.structuredContent["result"]["asset_ref"]
            state = imported.structuredContent["state"]
            self.assertEqual(state["head"], 0)
            placed = await call_operation(client, "instantiate_geometry_asset", {
                "entity_id": "mcp-cube", "asset_ref": ref, "translation_m": [2, 3, 4],
                "base_version": state["world_version"], "expected_revision": state["revision"],
                "session_id": state["session_id"],
            })
            self.assertFalse(placed.isError, placed.content)
            args = {"branch": "main", "step": 1}
            snapshot = await call_operation(client, "state_read", args)
            self.assertFalse(snapshot.isError, snapshot.content)
            self.assert_same_operation_reply(snapshot.structuredContent, call_http(url, "state_read", args))
            result = snapshot.structuredContent["result"]
            self.assertEqual(result["selection"], ["mcp-cube"])
            entity, = result["world"]["entities"]
            self.assertEqual(entity["geometry_ref"], ref)
            self.assertEqual(entity["translation_m"], [2, 3, 4])
            inventory_args = {"asset_ref": ref, "offset": 0, "limit": 1}
            inventory = await call_operation(client, "list_geometry_parts", {**inventory_args, "request_branch": "main"})
            self.assertFalse(inventory.isError, inventory.content)
            self.assert_same_operation_reply(inventory.structuredContent, call_http(url, "list_geometry_parts", inventory_args))
            self.assertEqual(inventory.structuredContent["result"]["parts"][0]["part_id"], "A002")
            self.assertEqual(inventory.structuredContent["result"]["next_offset"], None)
            bounds_args = {"branch": "main", "step": 1, "entity_id": "mcp-cube", "part_id": "A002"}
            bounds = await call_operation(client, "query_entity_bounds", bounds_args)
            self.assertFalse(bounds.isError, bounds.content)
            self.assert_same_operation_reply(bounds.structuredContent, call_http(url, "query_entity_bounds", bounds_args))
            self.assertEqual(bounds.structuredContent["result"]["branch"], "main")
            self.assertNotEqual(
                bounds.structuredContent["result"]["source_geometry_bounds_world_m"],
                bounds.structuredContent["result"]["occupied_representation_bounds_world_m"],
            )
            components_args = {"asset_ref": ref, "part_id": "A002", "component_limit": 1}
            components = await call_operation(
                client, "analyze_geometry_components", {**components_args, "request_branch": "main"},
                include_diagnostics=True,
            )
            self.assertFalse(components.isError, components.content)
            http_components = call_http(url, "analyze_geometry_components", components_args)
            self.assertFalse(components.structuredContent["result"]["geometry_reads"]["component_index_cache_hit"])
            self.assertTrue(http_components["result"]["geometry_reads"]["component_index_cache_hit"])
            self.assert_same_measured_query(components.structuredContent, http_components)
            for name, asset_args in (("list_geometry_parts", inventory_args), ("analyze_geometry_components", components_args)):
                missing = await call_operation(
                    client, name, {**asset_args, "request_branch": "missing"},
                    include_diagnostics=name == "analyze_geometry_components",
                )
                self.assertTrue(missing.isError)
                self.assertIn("unknown branch", missing.structuredContent["error"])
                self.assert_same_operation_reply(missing.structuredContent, call_http(url, name, asset_args, branch="missing"))
            component_result = components.structuredContent["result"]
            self.assertTrue(component_result["complete_for_source_surface"])
            self.assertEqual(component_result["candidate_coverage_status"], "conservative_complete")
            component_id = component_result["components"][0]["component_id"]
            posed_args = {"asset_ref": ref, "root_names": ["A002"], "pivot_m": [0, 0, 0],
                          "axis": "z", "angle_deg": 35, "translation_m": [1, 2, 0]}
            posed = await call_operation(client, "model-export-posed-glb", posed_args)
            self.assertFalse(posed.isError, posed.content)
            output = posed.structuredContent["result"]
            self.assertEqual(posed.content[output["content_index"]].resource.blob,
                             call_http(url, "model-export-posed-glb", posed_args)["result"]["content_base64"])
            self.assertEqual(posed.structuredContent["state"]["head"], 1)
            component_page_args = {"asset_ref": ref, "part_id": "A002",
                                   "component_id": component_id, "face_limit": 1, "include_triangles": True}
            component_page = await call_operation(
                client, "analyze_geometry_components", component_page_args, include_diagnostics=True,
            )
            self.assertFalse(component_page.isError, component_page.content)
            self.assert_same_operation_reply(component_page.structuredContent,
                                             call_http(url, "analyze_geometry_components", component_page_args))
            self.assertEqual(len(component_page.structuredContent["result"]["selected_component"]["face_ids"]), 1)
            page = component_page.structuredContent["result"]["selected_component"]
            self.assertEqual((len(page["triangles_m"]), page["coordinate_space"]), (1, "asset_local"))
            region = await call_operation(client, "geometry-inspect-surface-region",
                                         {"asset_ref": ref, "part_id": "A002", "face_ids": page["face_ids"]},
                                         include_diagnostics=True)
            self.assertFalse(region.isError, region.content)
            self.assertEqual(region.structuredContent["result"]["components"][0]["face_ids"], page["face_ids"])
            surface_query_args = {"branch": "main", "step": 1, "entity_id": "mcp-cube",
                                  "part_id": "A002", "point_m": [2, 3, 4]}
            surface_query = await call_operation(client, "query_point_to_part", surface_query_args)
            self.assertFalse(surface_query.isError, surface_query.content)
            self.assert_same_measured_query(surface_query.structuredContent,
                             call_http(url, "query_point_to_part", surface_query_args))
            self.assertTrue(surface_query.structuredContent["result"]["complete_for_source_surface"])
            self.assertEqual(surface_query.structuredContent["result"]["geometry_basis"],
                             "source_triangle_surface_candidates")
            projection_args = {
                "branch": "main", "step": 1, "entity_id": "mcp-cube", "part_id": "A002",
                "gate_segment_m": [[2, 3], [3, 3]], "threshold_m": 0,
            }
            projection = await call_operation(client, "geometry-measure-projection-distance", projection_args)
            self.assertFalse(projection.isError, projection.content)
            self.assert_same_measured_query(projection.structuredContent,
                             call_http(url, "geometry-measure-projection-distance", projection_args))
            projection_result = projection.structuredContent["result"]
            self.assertEqual(projection_result["distance_interval_m"], [0, 0])
            self.assertTrue(projection_result["source_complete"])
            self.assertEqual(projection_result["source_completeness_basis"],
                             "hash_verified_source_mesh_all_faces")
            self.assertEqual(projection_result["witness"]["part_id"], "A002")
            area_args = {"branch": "main", "step": 1, "entity_id": "mcp-cube", "part_id": "A002"}
            area = await call_operation(client, "geometry-measure-surface-area", area_args)
            self.assertFalse(area.isError, area.content)
            self.assert_same_measured_query(area.structuredContent, call_http(url, "geometry-measure-surface-area", area_args))
            area_result = area.structuredContent["result"]
            self.assertTrue(area_result["source_complete"])
            self.assertEqual(area_result["source_completeness_basis"], "all_imported_part_triangles")
            self.assertEqual(area_result["unit"], "m^2")
            self.assertAlmostEqual(area_result["surface_area_m2"], 6 * 2.5 ** 2)
            section_args = {**area_args, "plane_point_m": [2, 3, 5.25], "plane_normal": [0, 0, 1]}
            section = await call_operation(client, "geometry-measure-section", section_args)
            self.assertFalse(section.isError, section.content)
            self.assert_same_measured_query(section.structuredContent, call_http(url, "geometry-measure-section", section_args))
            self.assertEqual(section.structuredContent["result"]["area_status"], "determined")
            self.assertAlmostEqual(section.structuredContent["result"]["section_area_m2"], 2.5 ** 2)
            measures = [
                ("geometry-measure-volume", area_args, "volume_m3", 2.5 ** 3),
                ("geometry-measure-projection", {"entity_id": "mcp-cube", "branch": "main",
                                                 "step": 1, "part_ids": ["A002"]},
                 "projected_area_m2", 2.5 ** 2),
                ("geometry-find-section", {**section_args, "offset_range_m": [0, .1],
                                           "target_area_m2": 2.5 ** 2}, "offset_m", 0),
            ]
            for name, measure_args, field, expected in measures:
                reply = await call_operation(client, name, measure_args)
                self.assertFalse(reply.isError, reply.content)
                self.assert_same_measured_query(reply.structuredContent, call_http(url, name, measure_args))
                self.assertAlmostEqual(reply.structuredContent["result"][field], expected)
            part, = result["geometry_assets"][ref]["parts"]
            self.assertEqual(part["part_id"], "A002")
            self.assertGreater(part["octree"]["occupied_cells"], 0)
            node_args = {"asset_ref": ref, "part_id": "A002", "depth": 0, "morton": 0}
            node = await call_operation(client, "read_geometry_asset", node_args, include_diagnostics=True)
            self.assertFalse(node.isError, node.content)
            via_http = call_http(url, "read_geometry_asset", node_args)
            via_mcp = dict(node.structuredContent)
            cold = dict(via_mcp.pop("geometry_reads"))
            warm = dict(via_http.pop("geometry_reads"))
            for field in ("indexed_node_db_reads", "planar_block_node_reads", "planar_block_directory_db_reads",
                          "planar_block_profile_db_reads"):
                self.assertLessEqual(warm.pop(field), cold.pop(field))
            self.assertEqual(cold, warm)
            self.assert_same_operation_reply(via_mcp, via_http)
            self.assertEqual(node.structuredContent["result"]["node"]["state"], "branch")
            self.assertEqual(len(node.structuredContent["result"]["children"]), 8)
            address = {"branch": "main", "step": 1, "entity_id": "mcp-cube",
                       "part_id": "A002", "depth": 0, "morton": 0}
            chosen = call_http(url, "set_region_focus", address, expected_revision=placed.structuredContent["state"]["revision"])
            shared = (await call_operation(client, "read_region_focus", args)).structuredContent["result"]
            self.assertEqual(shared["focus"], chosen["result"]["focus"])
            child = next(c for c in shared["focus"]["children"] if c["stored"])
            narrowed = await call_operation(client, "set_region_focus", {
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
        async with mcp_client(url, profile="full") as client:
            async def capture():
                before = call_http(url, "history_read", {"include_record": True})
                http = call_http(url, "capture_view", args)
                reply = await call_operation(client, "capture_view", args)
                self.assertFalse(reply.isError)
                self.assertEqual(reply.structuredContent["state"], before["state"])
                result = reply.structuredContent["result"]
                self.assertEqual((result["branch"], result["step"], result["world_version"]),
                                 ("main", before["state"]["head"], before["state"]["world_version"]))
                self.assertEqual([block.type for block in reply.content], ["image", "image", "text"])
                self.assertIn(f"Execution ID: {reply.structuredContent['execution_id']}.", reply.content[-1].text)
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
                measured = await call_operation(client, "query_cube_clearance", {
                    **query_args, "request_branch": "main", "session_id": before["state"]["session_id"]})
                self.assertFalse(measured.isError)
                self.assertEqual(measured.structuredContent["result"]["interval_m"], [-.125, -.125])
                self.assertEqual(measured.structuredContent["result"]["query_options"]["max_cells"], 3)
                self.assertEqual(call_http(url, "history_read", {"include_record": True}), before)
                scene_measure = await call_operation(client, "query_scene_distance", {
                    "branch": "main", "step": before["state"]["head"], "point_m": [.125, .125, .125],
                    "query_options": {"epsilon_m": 1e-5, "max_cells": 1},
                    "request_branch": "main", "session_id": before["state"]["session_id"],
                })
                self.assertFalse(scene_measure.isError)
                self.assertEqual(scene_measure.structuredContent["result"]["interval_m"], [0, 0])
                self.assertEqual(scene_measure.structuredContent["result"]["source_policy"], "exact_v1_cube")
                self.assertEqual(call_http(url, "history_read", {"include_record": True}), before)
                relation = await call_operation(client, "query_entity_relation", {
                    "branch": "main", "step": before["state"]["head"],
                    "entity_a_id": "cube-0-0-0", "entity_b_id": "cube-1-0-0",
                    "request_branch": "main", "session_id": before["state"]["session_id"],
                })
                self.assertFalse(relation.isError)
                self.assertEqual(relation.structuredContent["result"]["relation"], "contact")
                self.assertEqual(relation.structuredContent["result"]["distance_interval_m"], [0, 0])
                self.assertEqual(call_http(url, "history_read", {"include_record": True}), before)
                return pictures

            moved = await capture()
            sheet = await call_operation(client, "capture_view", {"entity_id": "cube-0-0-0", "layout": "sheet",
                                                                  "step": 1, "width": 64, "height": 64})
            self.assertFalse(sheet.isError, sheet.content)
            self.assertEqual([block.type for block in sheet.content], ["image", "text"])
            meta, = sheet.structuredContent["result"]["images"]
            self.assertEqual(meta["content_index"], 0)
            self.assertEqual([panel["view"] for panel in meta["panels"]],
                             ["front", "left", "isometric", "back", "right", "top"])
            self.assertEqual(struct.unpack(">II", base64.b64decode(sheet.content[0].data)[16:24]),
                             (meta["width"], meta["height"]))
            undo = await call_operation(client, "history_undo", {"expected_revision": 0})
            self.assertFalse(undo.isError)
            self.assertNotEqual((await capture())[0], moved[0])
            redo = await call_operation(client, "history_redo", {"expected_revision": 1})
            self.assertFalse(redo.isError)
            self.assertEqual(await capture(), moved)
            bad_view = await call_operation(client, "capture_view", {"views": ["unknown"]})
            self.assertTrue(bad_view.isError)
            self.assertEqual([block.type for block in bad_view.content], ["text"])
            self.assertEqual(bad_view.structuredContent["status"], "failed")

    async def exercise(self, url):
        async with mcp_client(url, profile="full") as client:
            catalog = {tool.name: tool for tool in (await client.list_tools()).tools}
            self.assertEqual(set(catalog), {"search_tools", "describe_tool", "call_tool"})
            with urlopen(f"{url}/api/tools") as response:
                definitions = {tool["name"]: tool for tool in json.load(response)["tools"]}
            catalog = {
                name: await describe_operation(
                    client, name, include_diagnostics=definition["agent_visibility"] == "diagnostic",
                )
                for name, definition in definitions.items()
            }
            protocol_fields = {"call_id", "request_branch", "tool_version", "session_id"}
            for name, tool in catalog.items():
                metadata = {key: definitions[name][key]
                            for key in ("tool_version", "effect", "scope", "tool_group", "octree_usage",
                                        "agent_visibility")}
                self.assertEqual(tool.meta["angrid"], metadata)
                self.assertEqual(tool.title, definitions[name]["title"])
                self.assertTrue(protocol_fields <= tool.inputSchema["properties"].keys())
                self.assertEqual(set(tool.inputSchema["required"]),
                                 set(definitions[name]["inputSchema"]["required"]) | set(definitions[name]["required_envelope"]))
                self.assertEqual(tool.inputSchema["properties"]["tool_version"]["enum"], [metadata["tool_version"]])
            cube_options = catalog["query_cube_clearance"].inputSchema["properties"]["query_options"]
            self.assertEqual(cube_options["properties"]["source_policy"]["enum"], ["exact_v1_cube"])
            relation_options = catalog["query_entity_relation"].inputSchema["properties"]["query_options"]
            self.assertEqual(relation_options["properties"]["source_policy"]["default"], "adaptive_cells")
            self.assertIn("triangle_budget", relation_options["properties"])
            self.assertEqual(relation_options["if"]["required"], ["triangle_budget"])
            self.assertEqual(relation_options["then"]["required"], ["source_policy"])
            self.assertEqual(relation_options["then"]["properties"]["source_policy"]["enum"],
                             ["adaptive_cells", "source_surface", "source_topology"])
            topology_rule = relation_options["allOf"][0]
            self.assertIn({"required": ["epsilon_m"]}, topology_rule["then"]["not"]["anyOf"])
            self.assertEqual(catalog["geometry-measure-surface-area"].meta["angrid"]["tool_group"], "geometry")
            self.assertEqual(catalog["history_read"].meta["angrid"]["tool_group"], "history")
            self.assertEqual(catalog["capture_view"].meta["angrid"]["tool_group"], "view")
            self.assertIn("branch", catalog["history_switch"].inputSchema["required"])
            self.assertIn("expected_revision", catalog["history_undo"].inputSchema["required"])
            read = await call_operation(client, "history_read", {"step": 3, "branch": "main", "request_branch": "main"})
            self.assertFalse(read.isError)
            observed = read.structuredContent["state"]
            absent = await call_operation(client, "history_read", {"branch": "absent", "request_branch": "main"})
            self.assertTrue(absent.isError)
            self.assertEqual(absent.structuredContent["error_code"], "branch_conflict")
            self.assertEqual(absent.structuredContent["state"], observed)
            options = {"tool_version": 1, "call_id": "undo-1", "expected_revision": observed["revision"],
                       "session_id": observed["session_id"]}
            disconnected = await call_operation(client, "history_undo", {**options, "session_id": "old-session"})
            self.assertTrue(disconnected.isError)
            self.assertEqual(disconnected.structuredContent["error_code"], "session_conflict")
            self.assertEqual(disconnected.structuredContent["state"], observed)
            undo = await call_operation(client, "history_undo", {**options, "request_branch": "main"})
            self.assertFalse(undo.isError)
            self.assertEqual(undo.structuredContent["call_id"], "undo-1")
            self.assertEqual(undo.structuredContent["state"]["head"], 2)
            state = call_http(url, "history_read", {})["state"]
            self.assertEqual(state, undo.structuredContent["state"])
            conflict = await call_operation(client, "history_redo", {"expected_revision": observed["revision"]})
            self.assertTrue(conflict.isError)
            self.assertEqual(conflict.structuredContent["state"], state)
            redo_options = {"call_id": "redo-1", "expected_revision": state["revision"]}
            redo = call_http(url, "history_redo", {}, branch="main", **redo_options)
            self.assertEqual(redo["state"]["head"], 3)
            self.assert_same_operation_reply(undo.structuredContent, call_http(url, "history_undo", {}, branch="main", **options))
            retried = await call_operation(client, "history_redo", {"request_branch": "main", **redo_options})
            self.assertFalse(retried.isError)
            self.assert_same_operation_reply(retried.structuredContent, redo)
            changed = await call_operation(client, "history_undo", {"request_branch": "main", **options,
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
                reply = await call_operation(client, name, {**args, **options, "request_branch": "main"})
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
            rejected = await call_operation(client, "translate", {**args, **options, "request_branch": "main"})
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
