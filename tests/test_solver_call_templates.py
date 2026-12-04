import asyncio
from copy import deepcopy

import pytest

from angrid.geometry.assets.native_geometry import generate_plate_asset
from angrid.protocol.tool_discovery import search_tools
from angrid.protocol.tools import tool_definitions
from angrid.transport.mcp import profile_catalog
from tests.test_documents import serve
from tests.test_mcp import mcp_client


def test_templates_only_for_exact_supported_managed_calls():
    catalog = tool_definitions()
    name = "geometry-query-spatial"
    assert search_tools(catalog, "HDDA", literal_only=True) == []
    for row in (search_tools(catalog, "geometry-select-cells", literal_only=True)[0],
                search_tools(catalog, "projection", literal_only=True)[0],
                search_tools(catalog, name, include_diagnostics=True)[0]):
        assert "call_template" not in row
    old = deepcopy(next(entry for entry in catalog if entry["name"] == name))
    variants = old["inputSchema"]["properties"]["operations"]["items"]["oneOf"]
    variants[:] = [v for v in variants if v["properties"]["op"]["const"] == "trace-segment"]
    options = dict(include_diagnostics=True, literal_only=True)
    assert search_tools([old], "VDB", **options) == []
    row, = search_tools([old], name, **options)
    assert row["call_template"]["arguments"]["operations"] == [{"op": "<op>"}]
    assert row["call_signature"]["operations_by_op"] == {"trace-segment": ["start", "end"]}
    variants[0]["oneOf"] = [{"required": ["alternate"]}]
    assert "call_template" not in search_tools([old], "HDDA", **options)[0]
    write = deepcopy(next(entry for entry in catalog if entry["name"] == "project-save-finding"))
    del write["required_envelope"]
    assert "call_template" not in search_tools([write], write["name"], literal_only=True)[0]


def test_literal_tool_id_in_longer_query_adds_one_receipt_and_preserves_ranking():
    catalog = profile_catalog(tool_definitions(), "voxel")
    tool = "geometry-query-spatial"
    options = dict(literal_only=True, include_diagnostics=True)
    for keywords in ("trace segment ordered cells", "segment_cells"):
        query = f"{tool} {keywords}"
        rows = search_tools(catalog, query, **options)
        fuzzy = search_tools(catalog, f"geometry query spatial {keywords}", **options)
        assert len(rows) > 1
        assert [r["name"] for r in rows] == [r["name"] for r in fuzzy]
        assert all("call_template" not in r for r in fuzzy)
        hit, = [r for r in rows if "call_template" in r]
        assert hit["name"] == tool
        assert hit["call_template"]["arguments"]["operations"] == [{"op": "<op>"}]
        assert hit["call_signature"]["operations_by_op"]["trace-segment"] == ["start", "end"]
        assert "signed-distance" not in hit["call_signature"]["operations_by_op"]
        assert all(r["name"] != tool for r in search_tools(catalog, query, literal_only=True))
        assert all("call_template" not in r for r in search_tools(catalog, query, include_diagnostics=True))

    for query in (f"{tool} trace-segment signed-distance", f"{tool} select-brick trace-segment"):
        hit, = [r for r in search_tools(catalog, query, **options) if "call_template" in r]
        assert hit["call_template"]["arguments"]["operations"] == [{"op": "<op>"}]
    hit, = [r for r in search_tools(catalog, f"{tool} (TRACE-SEGMENT) cells", **options) if "call_template" in r]
    assert hit["call_template"]["arguments"]["operations"] == [{"op": "trace-segment", "start": "<start>", "end": "<end>"}]


def test_named_receipt_requires_a_single_whole_read_only_tool_id():
    catalog = tool_definitions()
    options = dict(literal_only=True, include_diagnostics=True)
    for query in ("new-geometry-query-spatial cells", "geometry-query-spatial_extra cells",
                  "geometry-query-spatial2", "geometry-query-spatial or state_read",
                  "geometry-query-spatial project-save-finding", "project-save-finding measurements",
                  "geometry-select-cells current", "trace segment ordered cells"):
        assert all("call_template" not in row for row in search_tools(catalog, query, **options))
    hit, = [r for r in search_tools(catalog, "current (state_read)", **options) if "call_template" in r]
    assert hit["call_template"] == {"name": "state_read", "arguments": {}}


def test_managed_templates_can_be_filled_and_executed_over_stdio(tmp_path):
    pytest.importorskip("mcp")
    asset = generate_plate_asset(width_m=.5, depth_m=.5, thickness_m=.5, voxel_size_m=.25)

    async def exercise(url):
        async with mcp_client(url, profile="voxel", task_brief=True) as client:
            async def exact(query, *, diagnostics=False):
                reply = await client.call_tool("search_tools", {"query": query, "include_diagnostics": diagnostics})
                row, = reply.structuredContent["tools"]
                return row

            trace = await exact("HDDA", diagnostics=True)
            template = trace["call_template"]
            assert template == {
                "name": "geometry-query-spatial", "include_diagnostics": True,
                "arguments": {"asset_ref": "<asset_ref>", "part_id": "<part_id>",
                              "operations": [{"op": "trace-segment", "start": "<start>", "end": "<end>"}]},
            }
            template["arguments"].update(asset_ref=asset["asset_ref"], part_id="plate")
            template["arguments"]["operations"][0].update(start=[0, 0, 0], end=[.25, .25, .25])
            measured = await client.call_tool("call_tool", template)
            assert not measured.isError, measured.content
            assert measured.structuredContent["result"]["operations"][0]["op"] == "trace-segment"

            grouped = await exact("geometry-query-spatial", diagnostics=True)
            assert set(grouped["call_signature"]["operations_by_op"]) == {
                "dag-stats", "select-dag", "select-brick", "material-vdb", "trace-segment"}
            assert grouped["call_template"]["arguments"]["operations"] == [{"op": "<op>"}]

            template = (await exact("state_read"))["call_template"]
            assert template == {"name": "state_read", "arguments": {}}
            state = await client.call_tool("call_tool", template)
            revision = state.structuredContent["state"]["revision"]
            template = (await exact("project-save-finding"))["call_template"]
            assert template["arguments"] == {name: f"<{name}>" for name in ("id", "title", "summary", "expected_revision")}
            template["arguments"].update(id="trace", title="Segment", summary="Measured", expected_revision=revision)
            saved = await client.call_tool("call_tool", template)
            assert not saved.isError, saved.content
            assert saved.structuredContent["result"]["id"] == "trace"

    with serve(tmp_path / "templates.db") as server:
        with server.documents.use("default") as session, session.locked_store() as store:
            store.put_asset(asset["asset_ref"], asset)
        asyncio.run(exercise(f"http://127.0.0.1:{server.server_port}"))
