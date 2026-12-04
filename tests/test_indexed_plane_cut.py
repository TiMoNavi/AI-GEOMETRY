"""The voxel workflow can retain an indexed surface through a planar cut."""

import asyncio
import base64
from contextlib import closing
from io import BytesIO
from unittest.mock import patch

import numpy as np
import pytest
import trimesh

from angrid.application.session import Session
from angrid.core.world import read_json


def invoke(session, tool, **args):
    result = session.invoke(tool, args, expected_revision=session.revision)
    assert result["status"] == "ok", result.get("error")
    return result["result"]


def test_indexed_cut_parent_faces_cap_and_reopened_siblings(tmp_path):
    database = tmp_path / "project.sqlite"
    with closing(Session(read_json("examples/m1/empty.json"), db_path=database)) as session:
        asset = invoke(session, "import_model", source_path="GLTF/AI_Geometry_Input.glb",
                       part_ids=["A001", "A002"], voxel_size_m=.1)
        ref = asset["asset_ref"]
        invoke(session, "instantiate_geometry_asset", entity_id="pair", asset_ref=ref,
               base_version=0, translation_m=[3., -2., 0.])
        original = session._store.indexed_surface_faces(ref, "A001")
        original_cube = session._store.indexed_surface_faces(ref, "A002")
        cut_height = float(original[:, :, 2].min()) + .5
        args = dict(entity_id="pair", part_id="A001", base_version=1, plane_point_m=[0., 0., cut_height],
                    plane_normal=[0., 0., 1.], keep_side="positive", surface_policy="indexed_only")
        with patch.object(session._store, "surface_bytes", side_effect=AssertionError("implicit source read")):
            denied = session.invoke("geometry-split-part", {**args, "triangle_budget": len(original)},
                                    expected_revision=session.revision)
            assert denied["status"] == "failed" and "triangle_budget" in denied["error"]
            assert denied["geometry_reads"]["indexed_surface_face_reads"] == 0
            assert session.world["version"] == 1 and session.world["entities"][0]["geometry_ref"] == ref
            response = invoke(session, "geometry-split-part", **args)
            edit = response["step"]["geometry_edit"]
            assert 0 < edit["candidate_triangle_count"] < len(original)
            assert response["geometry_reads"]["indexed_surface_face_reads"] == len(original) + len(original_cube)
            assert response["geometry_reads"]["source_blob_reads"] == 0
    with closing(Session(read_json("examples/m1/empty.json"), db_path=database)) as session:
        with patch.object(session._store, "surface_bytes", side_effect=AssertionError("implicit source read")):
            same_cube = session._store.indexed_surface_faces(edit["remaining_ref"], "A002")
            np.testing.assert_array_equal(same_cube, original_cube)
            result = invoke(session, "model-export-geometry", surface="indexed", entity_ids=["pair"],
                            mode="parts", verify_mesh=True)
            labels = result["meshes"][0]["triangle_sources"][0]["cut_provenance"]["parent"]["source_face_ids"]
            faces = session._store.indexed_surface_faces(edit["retained_ref"], "A001")
            high = np.all(original[:, :, 2] > cut_height + 1e-9, axis=1)
            ids = [(i, parent) for i, parent in enumerate(labels) if parent is not None and high[parent]]
            retained, parents = np.array(ids).T
            assert len(set(parents)) == len(parents) == high.sum()
            checks = edit["stored_mesh_checks"]["positive"]
            assert checks["fully_retained_source_faces"] == len(parents)
            assert checks["max_retained_vertex_error_m"] == pytest.approx(
                np.linalg.norm(faces[retained] - original[parents], axis=2).max())
            assert checks["asset_ref"] == edit["retained_ref"]
            assert checks["watertight"] and checks["winding_consistent"]
            assert checks["boundary_edge_count"] == checks["duplicate_face_count"] == checks["nonmanifold_edge_count"] == 0
            np.testing.assert_allclose(faces[retained], original[parents], atol=1e-6, rtol=0)
            mesh = trimesh.load_scene(BytesIO(base64.b64decode(result["content_base64"])),
                                      file_type="glb").to_geometry()
            caps = mesh.triangles[np.array([parent is None for parent in labels])]
            area = np.linalg.norm(np.cross(caps[:, 1] - caps[:, 0], caps[:, 2] - caps[:, 0]), axis=1).sum() / 2
            assert np.max(np.abs(caps[:, :, 1] - cut_height)) < 1e-6
            assert area == pytest.approx(2.35357293648, abs=1e-6)
            assert checks["stored_cap_area_m2"] == pytest.approx(area)
            assert checks["cap_face_count"] == len(caps)
            assert mesh.volume == pytest.approx(3.53097369016, abs=1e-6)
            assert mesh.is_watertight and mesh.is_winding_consistent


def test_incomplete_coordinate_index_leaves_original_editable():
    with closing(Session(read_json("examples/m1/empty.json"))) as session:
        ref = invoke(session, "geometry-create-plate", width_m=.2, depth_m=.1,
                     thickness_m=.1, voxel_size_m=.05)["asset_ref"]
        invoke(session, "instantiate_geometry_asset", entity_id="plate", asset_ref=ref,
               base_version=0, translation_m=[0., 0., 0.])
        session._store.db.execute("DELETE FROM surface_faces WHERE face_id=3")
        with patch.object(session._store, "surface_bytes", side_effect=AssertionError("implicit source read")):
            failed = session.invoke("geometry-split-part", {"base_version": 1, "entity_id": "plate",
                "part_id": "plate", "plane_point_m": [.1, 0., 0.], "plane_normal": [1., 0., 0.],
                "keep_side": "negative", "surface_policy": "indexed_only"}, expected_revision=session.revision)
        assert failed["status"] == "failed" and "missing indexed triangle" in failed["error"]
        assert session.world["version"] == 1 and session.world["entities"][0]["geometry_ref"] == ref


def test_voxel_mcp_discovers_indexed_cut_and_rejects_source_policy(tmp_path):
    pytest.importorskip("mcp")
    from tests.test_documents import serve, request
    from tests.test_mcp import mcp_client, describe_operation, call_operation

    async def verify(url, doc):
        async with mcp_client(url, doc, profile="voxel") as client:
            search = await client.call_tool("search_tools", {"query": "裁剪网格并封口，保留曲面", "limit": 1})
            assert search.structuredContent["tools"][0]["name"] == "geometry-split-part"
            tool = await describe_operation(client, "geometry-split-part")
            assert tool.inputSchema["properties"]["surface_policy"]["enum"] == ["indexed_only"]
            denied = await call_operation(client, "geometry-split-part",
                                          {"base_version": 0, "entity_id": "sample", "part_id": "sample",
                                           "plane_point_m": [0, 0, 0], "plane_normal": [0, 0, 1],
                                           "surface_policy": "source_mesh", "source_message": "verify surface policy"})
            assert denied.isError
            async def run(name, **args):
                reply = await call_operation(client, name, args)
                assert not reply.isError, reply.content
                return reply.structuredContent

            state = (await run("history_read", limit=0))["state"]
            plate = await run("geometry-create-plate", width_m=.2, depth_m=.1, thickness_m=.1,
                              voxel_size_m=.05, expected_revision=state["revision"])
            placed = await run("instantiate_geometry_asset", base_version=state["world_version"],
                               expected_revision=plate["state"]["revision"], asset_ref=plate["result"]["asset_ref"],
                               entity_id="plate", translation_m=[0, 0, 0])
            cut = await run("geometry-split-part", base_version=placed["state"]["world_version"],
                            expected_revision=placed["state"]["revision"], entity_id="plate", part_id="plate",
                            plane_point_m=[.10, 0, 0], plane_normal=[1, 0, 0], keep_side="both",
                            positive_entity_id="right")
            details = cut["result"]["step"]["geometry_edit"]
            assert details["surface_policy"] == "indexed_only" and details["new_entity_id"] == "right"
            assert cut["result"]["geometry_reads"]["source_blob_reads"] == 0

    with serve(tmp_path / "documents.sqlite") as server:
        status, doc = request(server, "POST", "/api/documents", {"name": "indexed cut"})
        assert status == 201
        asyncio.run(verify(f"http://127.0.0.1:{server.server_port}", doc["document"]["id"]))
