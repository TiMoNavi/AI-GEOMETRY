from contextlib import closing
from hashlib import file_digest
import json
import subprocess
import sys

import trimesh

from angrid.application.session import Session
from angrid.core.world import new_world
from angrid.geometry.assets.native_geometry import generate_plate_asset
from angrid.geometry.backends import PartQueries
from angrid.geometry.io.glb_voxelization import voxelize_glb
from tests.test_documents import call, serve


def test_queries_bind_versioned_surface_faces_and_recover_a_missing_index(tmp_path):
    path = tmp_path / "two_plates.angrid"
    with closing(Session(new_world(), db_path=path)) as session, session.locked_store() as store:
        refs = []
        for width in (.5, 1):
            asset = generate_plate_asset(width_m=width, depth_m=.5, thickness_m=.5, voxel_size_m=.25)
            refs.append(asset["asset_ref"])
            store.put_asset(asset["asset_ref"], asset)
        store.db.execute("DELETE FROM surface_face_sets")
        request = {"op": "signed-distance", "points": [[.75, .25, .25]], "threshold_m": 0, "resolution": 3}
        for ref, expected in zip(refs, (True, False), strict=True):
            part = PartQueries.from_store(store, ref, "plate")
            assert part.run(request)["results"][0]["meets_threshold"] == expected
        assert store.db.execute("SELECT count(*) FROM surface_face_sets").fetchone()[0] == 2


def test_cli_runs_single_operation_and_batch_on_a_temporary_document(tmp_path):
    source = tmp_path / "original.angrid"
    with closing(Session(new_world(), db_path=source)) as session, session.locked_store() as store:
        asset = generate_plate_asset(width_m=.5, depth_m=.5, thickness_m=.5, voxel_size_m=.25)
        ref = asset["asset_ref"]
        store.put_asset(ref, asset)
    with source.open("rb") as stream:
        before = file_digest(stream, "sha256").digest()
    cmd = [sys.executable, "-B", "-m", "angrid", "spatial", str(source), "--asset-ref", ref, "--part", "plate"]
    for operations in ({"op": "dag-stats"}, [{"op": "select-brick", "brick_size": 8, "max_nodes": 1}]):
        reply = subprocess.run(cmd, input=json.dumps(operations), capture_output=True, text=True)
        assert reply.returncode == 0, reply.stderr
        receipt = json.loads(reply.stdout)
        assert receipt["asset_ref"] == ref and receipt["part_id"] == "plate"
        expected = operations if isinstance(operations, dict) else operations[0]
        assert receipt["operations"][0]["op"] == expected["op"]
    with source.open("rb") as stream:
        assert file_digest(stream, "sha256").digest() == before


def test_http_batch_selection_and_errors_for_unknown_layouts_and_open_surfaces(tmp_path):
    scene = trimesh.Scene()
    scene.add_geometry(trimesh.Trimesh(vertices=[[0, 0, 0], [1, 0, 0], [0, 1, 0]],
                                       faces=[[0, 1, 2]], process=False), node_name="sheet")
    blob = scene.export(file_type="glb")
    faces = {}
    asset = voxelize_glb(blob, .25, surface_faces=faces)
    ref = asset["asset_ref"]
    path = tmp_path / "server.angrid"
    with closing(Session(new_world(), db_path=path)) as session, session.locked_store() as store:
        store.put_geometry_blob(asset["source_blob_ref"], blob)
        store.put_asset(ref, asset, surface_faces=faces)
    with serve(path) as server:
        def invoke(operations):
            return call(server, "default", "geometry-query-spatial",
                        dict(asset_ref=ref, part_id="sheet", operations=operations))

        success = invoke([{"op": "select-dag", "max_nodes": 3}, {"op": "select-brick", "max_nodes": 3}])
        assert success["status"] == "ok"
        dag, brick = success["result"]["operations"]
        assert dag["result"] == brick["result"]
        for op, reason in (({"op": "select-brick", "brick_size": 2}, "brick_size"),
                           ({"op": "signed-distance", "resolution": 3, "points": [[0, 0, 0]], "threshold_m": 0},
                            "closed solid")):
            rejected = invoke([op])
            assert rejected["status"] == "failed" and reason in rejected["error"]
