"""Material pages preserve logical octree addresses, implicit space and trace order."""

from contextlib import closing
from random import Random
from threading import RLock
from unittest.mock import patch

import pytest
import trimesh

from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.geometry_reads import current_geometry_reads, geometry_read_scope
from angrid.core.world import read_json
from angrid.geometry.assets.native_geometry import generate_plate_asset
from angrid.geometry.io.glb_voxelization import voxelize_glb
from angrid.persistence.store import BranchStore


def surface_asset(mesh):
    scene = trimesh.Scene()
    scene.add_geometry(mesh, node_name="part")
    faces = {}
    return voxelize_glb(scene.export(file_type="glb"), .125, surface_faces=faces), faces


def test_page_promotion_requires_two_distinct_addresses_from_the_same_page():
    plate = generate_plate_asset(width_m=1, depth_m=1, thickness_m=.375, voxel_size_m=.0625)
    with closing(BranchStore()) as store, geometry_read_scope():
        ref = plate["asset_ref"]
        store.put_asset(ref, plate)
        index = store.indexed_asset(ref, RLock(), material_pages=True)
        reads = current_geometry_reads.get()
        # Ordinary depth-three nodes 0 and 64 lie on opposite Morton pages.
        for key in (0, 64, 0):
            assert index.read_node("plate", 3, key) is not None
        assert reads.indexed_node_db_reads == 2
        assert reads.material_page_reads == reads.material_page_rows == 0

        assert index.read_node("plate", 3, 1) is not None
        assert reads.indexed_node_db_reads == 3
        assert reads.material_page_reads == 1 and 3 <= reads.material_page_rows <= 64

        queries = []
        store.db.set_trace_callback(queries.append)
        assert index.read_node("plate", 3, 2) is not None
        assert queries == []
        assert reads.material_page_reads == 1


@pytest.mark.parametrize("closed", [True, False])
def test_material_pages_preserve_explicit_nodes_and_missing_addresses(closed):
    if closed:
        mesh = trimesh.creation.icosphere(subdivisions=1)
        mesh.apply_scale([1.01, .99, 1])
    else:
        mesh = trimesh.Trimesh(vertices=[[-1, 0, 0], [1, 0, 0], [0, 1, .9], [1, 1, .8]],
                               faces=[[0, 1, 2], [1, 2, 3]], process=False)
    asset, faces = surface_asset(mesh)
    ref = asset["asset_ref"]
    tree = asset["parts"][0]["octree"]
    assert tree["default_leaf_state"] == ("empty" if closed else "unknown")
    expected = {(n["depth"], n["morton"]): {k: v for k, v in n.items() if k not in ("depth", "morton")}
                for n in tree["nodes"]}
    addresses = {(0, 0)}
    for (d, m), node in expected.items():
        if "child_mask" in node:
            addresses.update((d + 1, m * 8 + i) for i in range(8))
    assert addresses - expected.keys()
    addresses = sorted(addresses)
    Random(63).shuffle(addresses)
    lock = RLock()
    with closing(BranchStore()) as store:
        store.put_asset(ref, asset, surface_faces=faces)
        assert store.db.execute("SELECT count(*) FROM octree_planar_blocks").fetchone()[0] > 0
        if closed:
            assert store.db.execute("SELECT count(*) FROM octree_boundary_blocks").fetchone()[0] > 0
        page = store.indexed_asset(ref, lock, material_pages=True)
        point = store.indexed_asset(ref, lock, material_pages=False)
        source = store.indexed_asset(ref, lock, include_surface=True)
        for address in addresses:
            node = expected.get(address)
            material = {k: v for k, v in node.items() if k != "surface_refs"} if node else None
            assert page.read_node("part", *address) == material
            assert source.read_node("part", *address) == node
            assert point.read_node("part", *address) == material


def test_public_selection_preserves_budget_frontier_and_complete_trace():
    with closing(Session(read_json(EMPTY_WORLD))) as session:
        def invoke(tool, **kwargs):
            reply = session.invoke(tool, kwargs, expected_revision=session.revision)
            assert reply["status"] == "ok", reply.get("error")
            return reply["result"]

        plate = invoke("geometry-create-plate", width_m=1, depth_m=1, thickness_m=.375, voxel_size_m=.0625)
        invoke("instantiate_geometry_asset", base_version=0, entity_id="plate", asset_ref=plate["asset_ref"],
               translation_m=[.25, 0, 0])
        direct = session._store.indexed_asset

        def point_reader(*args, **kwargs):
            return direct(*args, **{**kwargs, "material_pages": False})

        for budget in (47, 257, 4096):
            query = dict(selection={"entity_id": "plate", "part_id": "plate"}, depth=4, max_nodes=budget,
                         states=["boundary", "empty"], scan_scope="whole_cell_inventory")
            with patch.object(session._store, "indexed_asset", side_effect=point_reader):
                before = invoke("geometry-select-cells", **query)
            session._store._clear_geometry_cache()
            after = invoke("geometry-select-cells", **query)
            reads = after.pop("geometry_reads")
            before.pop("geometry_reads")
            assert before == after
            assert bool(after["remaining_regions"]) == (budget != 4096)
            if budget >= 257:
                assert reads["material_page_reads"] > 0
                assert reads["indexed_surface_face_reads"] == 0


def test_failed_publication_cannot_leak_material_for_a_reused_sqlite_part_id():
    with closing(BranchStore()) as store:
        lock = RLock()
        local = generate_plate_asset(width_m=1, depth_m=1, thickness_m=.375, voxel_size_m=.0625)
        replacement = generate_plate_asset(width_m=1, depth_m=.875, thickness_m=.625, voxel_size_m=.0625)

        def publish_and_read(asset):
            ref = asset["asset_ref"]
            store.put_asset(ref, asset)
            part_id, = store.db.execute("SELECT id FROM octree_parts WHERE asset_ref=?", (ref,)).fetchone()
            rows = store.db.execute("SELECT depth,morton FROM octree_nodes WHERE part=?", (part_id,))
            index = store.indexed_asset(ref, lock, material_pages=True)
            return part_id, {(d, m): index.read_node("plate", d, m) for d, m in rows}

        with pytest.raises(RuntimeError, match="roll back"):
            with store.atomic():
                key, first = publish_and_read(local)
                raise RuntimeError("roll back")
        new_key, second = publish_and_read(replacement)
        assert new_key == key
        observed = {addr for addr in first.keys() & second.keys() if first[addr] != second[addr]}
        assert observed
        canonical = {(n["depth"], n["morton"]): {k: v for k, v in n.items()
                     if k not in ("depth", "morton", "surface_refs")} for n in replacement["parts"][0]["octree"]["nodes"]}
        assert all(node == canonical[addr] for addr, node in second.items())
