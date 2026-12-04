import asyncio
from importlib.util import find_spec
import json
import os
from unittest.mock import patch
from urllib.request import urlopen

import pytest

from angrid.geometry.assets.native_geometry import generate_plate_asset
from angrid.geometry.backends.brick import BrickTree
from angrid.geometry.backends.topology import VoxelDAG
from tests.test_documents import serve
from tests.test_mcp import call_operation, describe_operation, mcp_client


TOOL = "geometry-query-spatial"
CELL_OPS = {"dag-stats", "select-dag", "select-brick", "trace-segment", "material-vdb"}
SURFACE_OPS = {"signed-distance", "dual-contour", "rank-points"}


@pytest.mark.skipif(find_spec("mcp") is None, reason="requires the optional MCP SDK")
def test_profiles_describe_and_enforce_spatial_operations_before_forwarding(tmp_path):
    asset = generate_plate_asset(width_m=.5, depth_m=.5, thickness_m=.5, voxel_size_m=.25)
    ref = asset["asset_ref"]

    def arguments(ops):
        return {"asset_ref": ref, "part_id": "plate", "operations": ops}

    async def exercise(url):
        cells = [{"op": "dag-stats"}, {"op": "select-dag", "max_nodes": 3},
                 {"op": "select-brick", "max_nodes": 3}, {"op": "select-brick", "max_nodes": 1},
                 {"op": "trace-segment", "start": [0, 0, 0], "end": [.25, .25, .25]}]
        if os.environ.get("ANGRID_OPENVDB_PYTHON") or find_spec("openvdb"):
            cells.append({"op": "material-vdb", "coordinates": [[0, 0, 0]]})
        queries = {"points": [[.25, .25, .25]], "threshold_m": 0, "resolution": 3}
        surface = [{"op": "signed-distance", **queries}, {"op": "dual-contour", "resolution": 3},
                   {"op": "rank-points", **queries}]
        for profile in ("voxel", "full"):
            async with mcp_client(url, profile=profile) as client:
                for diagnostic in (False, True):
                    reply = await client.call_tool("search_tools", {"query": TOOL, "include_diagnostics": diagnostic})
                    assert [r["name"] for r in reply.structuredContent["tools"]] == ([TOOL] if diagnostic else [])
                described = await describe_operation(client, TOOL, include_diagnostics=True)
                schema = described.inputSchema["properties"]["operations"]["items"]["oneOf"]
                available = {r["properties"]["op"]["const"] for r in schema}
                assert available == (CELL_OPS if profile == "voxel" else CELL_OPS | SURFACE_OPS)

                if profile == "voxel":
                    assert "signed distance" not in described.description.lower()
                    for disallowed in surface:
                        rejected = await call_operation(client, TOOL, arguments([cells[0], disallowed]),
                                                        include_diagnostics=True)
                        assert rejected.isError and "unavailable in the voxel tool profile" in rejected.content[0].text
                    with urlopen(f"{url}/api/calls?order=asc", timeout=5) as response:
                        assert all(row["tool"] != TOOL for row in json.load(response)["calls"])
                ops = cells if profile == "voxel" else cells + surface
                with (patch("angrid.geometry.backends.topology.VoxelDAG", wraps=VoxelDAG) as dag,
                      patch("angrid.geometry.backends.brick.BrickTree", wraps=BrickTree) as bricks):
                    reply = await call_operation(client, TOOL, arguments(ops), include_diagnostics=True)
                assert not reply.isError, reply.content
                results = reply.structuredContent["result"]["operations"]
                assert [r["op"] for r in results] == [r["op"] for r in ops]
                assert results[1]["result"] == results[2]["result"]
                assert (dag.call_count, bricks.call_count) == (1, 1)

    with serve(tmp_path / "profiles.db") as server:
        with server.documents.use("default") as session, session.locked_store() as store:
            store.put_asset(ref, asset)
        asyncio.run(exercise(f"http://127.0.0.1:{server.server_port}"))
