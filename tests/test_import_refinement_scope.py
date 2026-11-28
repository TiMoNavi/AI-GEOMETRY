from contextlib import closing
from unittest.mock import patch

import pytest

from angrid.application.session import Session
from angrid.core.errors import WorldError
from angrid.core.world import new_world
from angrid.importers.local_refinement import check_refinement_scope


@pytest.mark.parametrize("base_pitch,box", [(.1, [[-.05]*3, [2.05]*3]), (.04, [[0]*3, [2]*3])])
def test_full_sphere_local_request_stops_before_base_voxelization(base_pitch, box):
    region = {"part_id": "A001", "region_m": box, "target_cell_size_m": .01}
    with closing(Session(new_world())) as session, patch(
            "angrid.geometry.io.glb_voxelization._voxelize_mesh", side_effect=AssertionError("base voxelization")
    ), patch("angrid.importers.local_refinement.refine_region", side_effect=AssertionError("refinement")):
        reply = session.invoke("import_model", {"source_path": "GLTF/AI_Geometry_Input.glb", "part_ids": ["A001"],
            "voxel_size_m": base_pitch, "local_refinement": {"regions": [region], "scan_scope": "local",
            "max_child_tests": 262144, "max_triangle_tests": 2000000}}, expected_revision=session.revision)
        assert reply["status"] == "failed" and "whole_part_refinement" in reply["error"]
        assert reply["geometry_reads"]["source_scene_decodes"] == 1 and reply["geometry_reads"]["indexed_node_lookups"] == 0
        assert session._store.db.execute("SELECT count(*) FROM assets").fetchone()[0] == 0


def test_small_local_slab_and_deliberate_whole_refinement(tmp_path):
    from tests.test_mcp import mcp_client, describe_operation, call_operation
    from tests.test_documents import serve, request
    import asyncio

    async def run(url, doc):
        async with mcp_client(url, doc, profile="voxel") as client:
            tool = await describe_operation(client, "import_model")
            assert tool.inputSchema["properties"]["local_refinement"]["properties"]["scan_scope"]["default"] == "local"
            state = (await call_operation(client, "history_read", {"limit": 0})).structuredContent["state"]
            region = {"part_id": "A001", "target_cell_size_m": .01, "region_m": [[0, 0, 0], [2, 2, 2]]}
            options = {"regions": [region], "max_child_tests": 8}
            args = {"source_path": "GLTF/AI_Geometry_Input.glb", "part_ids": ["A001"], "voxel_size_m": .1,
                    "local_refinement": options, "expected_revision": state["revision"]}
            refused = await call_operation(client, "import_model", args)
            assert refused.isError and "whole_part_refinement" in str(refused.content)
            state = (await call_operation(client, "history_read", {"limit": 0})).structuredContent["state"]
            args["expected_revision"] = state["revision"]
            options["scan_scope"] = "whole_part_refinement"
            allowed = await call_operation(client, "import_model", args)
            assert not allowed.isError, allowed.content
            args["expected_revision"] = allowed.structuredContent["state"]["revision"]
            options.pop("scan_scope")
            region["region_m"] = [[0, 0, .50], [2, 2, .50]]
            slab = await call_operation(client, "import_model", args)
            assert not slab.isError, slab.content

    pytest.importorskip("mcp")
    with serve(tmp_path / "db.sqlite") as server:
        status, doc = request(server, "POST", "/api/documents", {"name": "scope check"})
        assert status == 201
        asyncio.run(run(f"http://127.0.0.1:{server.server_port}", doc["document"]["id"]))


def test_scope_uses_selected_parts_asset_frame_and_allows_small_parts():
    bounds = {"plate": [[10., 3., 0.], [12., 5., 0.]], "pin": [[1., 4., 3.], [1.015, 4.03, 3.02]]}
    def check(part, box):
        check_refinement_scope([{"part_id": part, "region_m": box, "target_cell_size_m": .01}], bounds, .1)
    check("pin", [[.5, 3.5, 2.5], [2., 5., 4.]])
    check("plate", [[10., 3., 0.], [10.2, 5., 0.]])
    with pytest.raises(WorldError, match="plate"):
        check("plate", [[10., 3., 0.], [12., 5., 0.]])
