"""Public section queries using a shared, lazily prepared source-face hierarchy."""

from contextlib import closing
from unittest.mock import patch

import pytest
import trimesh

from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.world import read_json
from angrid.geometry.io.glb_voxelization import voxelize_glb
from angrid.geometry.queries.geometry_sections import measure_triangle_mesh_section


TOOL = "geometry-measure-section"
SECTION_EVIDENCE = ("intersected_face_ids", "segments", "contours", "coplanar_face_ids", "touch_points_m",
                    "section_area_m2", "area_status", "complete_for_section", "stop_reason")


def invoke(session, tool, **arguments):
    reply = session.invoke(tool, arguments, expected_revision=session.revision)
    assert reply["status"] == "ok", reply.get("error")
    return reply["result"]


@pytest.fixture
def open_surface():
    mesh = trimesh.creation.icosphere(subdivisions=2)
    mesh.update_faces(mesh.triangles_center[:, 0] < .7)
    scene = trimesh.Scene()
    scene.add_geometry(mesh, node_name="shell")
    faces = {}
    blob = scene.export(file_type="glb")
    asset = voxelize_glb(blob, .125, surface_faces=faces)
    ref = asset["asset_ref"]
    with closing(Session(read_json(EMPTY_WORLD))) as session:
        session._store.put_geometry_blob(asset["source_blob_ref"], blob)
        session._store.put_asset(ref, asset, surface_faces=faces)
        invoke(session, "instantiate_geometry_asset", entity_id="subject", asset_ref=ref,
               translation_m=[0, 0, 0], base_version=0)
        yield session, asset, faces["shell"]


def query(session, x, **overrides):
    args = dict(entity_id="subject", part_id="shell", surface_policy="indexed_only",
                plane_point_m=[x, 0, 0], plane_normal=[1, 0, 0], coordinate_space="asset_local")
    return invoke(session, TOOL, **{**args, **overrides})


def test_first_distinct_planes_promote_and_retain_every_face_witness(open_surface):
    session, asset, faces = open_surface
    first = query(session, .5)
    same = query(session, .5, plane_normal=[-4, 0, 0], plane_point_m=[.5, 1e15, 0])
    second = query(session, .75)
    third = query(session, .875)
    assert first["search_method"] == same["search_method"] == "octree"
    assert second["geometry_reads"]["surface_bvh_builds"] == 1
    assert third["geometry_reads"]["surface_bvh_cache_hits"] == 1
    assert third["geometry_reads"].get("surface_bvh_builds", 0) == 0
    for accelerated in (second, third):
        assert accelerated["search_method"] == "source_bvh_axis"
        assert accelerated["section_coverage_basis"] == "source_bvh_axis_slab"
        assert accelerated["visited_nodes"] == 0 and accelerated["bvh_node_tests"] > 0
    for result in (first, same, second, third):
        assert result["geometry_reads"]["source_blob_reads"] == 0
        assert result["intersected_face_ids"] and result["section_area_m2"] is None
        expected = measure_triangle_mesh_section(
            faces.tolist(), list(range(len(faces))), result["plane_point_m"], result["plane_normal"],
            source_complete=True, closed_mesh=False, volume_classifiable=False,
            mesh_origin=asset["parts"][0]["octree"]["origin_m"])
        assert {k: result[k] for k in SECTION_EVIDENCE} == {k: expected[k] for k in SECTION_EVIDENCE}


def test_large_cold_parts_can_reuse_an_index_built_for_clearance(open_surface):
    session, asset, _ = open_surface
    with patch("angrid.persistence.store.SECTION_BVH_MAX_BUILD_FACES", 64):
        assert query(session, .5)["search_method"] == "octree"
        cold = query(session, .625)
        assert cold["search_method"] == "octree" and cold["geometry_reads"].get("surface_bvh_builds", 0) == 0
        invoke(session, "instantiate_geometry_asset", entity_id="other", asset_ref=asset["asset_ref"],
               translation_m=[3, 0, 0], base_version=1)
        built = invoke(session, "geometry-measure-cell-clearance",
                       moving={"entity_id": "subject", "part_id": "shell"},
                       fixed={"entity_id": "other", "part_id": "shell"},
                       metric="indexed_surface", max_nodes=1, max_pairs=1)
        assert built["geometry_reads"]["surface_bvh_builds"] == 1
        warm = query(session, .625)
        assert warm["search_method"] == "source_bvh_axis"
        assert warm["geometry_reads"]["surface_bvh_cache_hits"] == 1
        assert {k: warm[k] for k in SECTION_EVIDENCE} == {k: cold[k] for k in SECTION_EVIDENCE}


def test_transformed_instances_compare_planes_in_local_coordinates(open_surface):
    session, asset, faces = open_surface
    assert query(session, .5)["search_method"] == "octree"
    shift = [2, -3, 1e12]
    invoke(session, "instantiate_geometry_asset", entity_id="posed", asset_ref=asset["asset_ref"],
           translation_m=shift, base_version=1)
    invoke(session, "geometry-rotate", ids=["posed"], pivot_m=shift, axis="y", angle_deg=90, base_version=2)
    for x, method in ((.5, "octree"), (.75, "source_bvh_axis")):
        anchor = [1e16, 0, shift[2] - x]
        result = query(session, x, entity_id="posed", coordinate_space="world",
                       plane_normal=[0, 0, -3], plane_point_m=anchor)
        assert result["search_method"] == method
        expected = measure_triangle_mesh_section(
            faces.tolist(), list(range(len(faces))), anchor, [0, 0, -3], source_complete=True,
            closed_mesh=False, volume_classifiable=False, coordinate_space="world",
            rotation_axes=[3, 2, -1], translation_m=shift, mesh_origin=asset["parts"][0]["octree"]["origin_m"])
        assert result["intersected_face_ids"]
        assert {k: result[k] for k in SECTION_EVIDENCE} == {k: expected[k] for k in SECTION_EVIDENCE}


def test_oblique_source_mesh_and_limited_budget_preserve_their_own_paths(open_surface):
    session, _, _ = open_surface
    query(session, .5)
    warm = query(session, .75)
    assert warm["search_method"] == "source_bvh_axis"
    limited = query(session, .75, triangle_budget=1)
    assert limited["search_method"] == "octree"
    assert limited["triangles_tested"] == 1 and limited["stop_reason"] == "triangle_budget_reached"
    assert query(session, .75, plane_normal=[1, .25, 0])["search_method"] == "octree"
    assert query(session, .75, surface_policy="source_mesh")["search_method"] == "octree"
    invoke(session, "geometry-rotate", base_version=1, ids=["subject"], pivot_m=[0, 0, 0],
           axis="y", angle_deg=30)
    assert query(session, .75, coordinate_space="world")["search_method"] == "octree"


def test_missing_face_set_never_promotes_legacy_source_to_complete(open_surface):
    session, _, _ = open_surface
    session._store.db.execute("DELETE FROM surface_face_sets")
    with patch.object(session._store, "surface_bytes", side_effect=AssertionError("unexpected source mesh decode")):
        for x in (.5, .75):
            reply = session.invoke(TOOL, dict(entity_id="subject", part_id="shell", surface_policy="indexed_only",
                                  plane_point_m=[x, 0, 0], plane_normal=[1, 0, 0]))
            assert reply["status"] == "failed" and "surface face index" in reply["error"]
