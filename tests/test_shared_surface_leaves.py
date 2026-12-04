"""Shared ordinary boundary evidence retains the public node and paging semantics."""

from contextlib import closing
import json
from threading import RLock

import pytest
import trimesh

from angrid.geometry.assets.native_geometry import generate_plate_asset
from angrid.geometry.io.glb_voxelization import voxelize_glb
from angrid.persistence.store import BranchStore


def test_two_cells_share_source_evidence_without_sharing_caller_mutations():
    plate = generate_plate_asset(width_m=1, depth_m=1, thickness_m=.375, voxel_size_m=.0625)
    ref = plate["asset_ref"]
    with closing(BranchStore()) as store:
        store.put_asset(ref, plate)
        indexes = [store.indexed_asset(ref, RLock(), include_surface=surface) for surface in (True, False)]
        source, material = indexes
        # Distinct ordinary leaves on the plate share these two native face IDs.
        rows = store.db.execute("SELECT depth,morton FROM octree_surface_refs "
                                "WHERE face_ids='[0,1]' ORDER BY depth,morton LIMIT 2").fetchall()
        first, second = rows
        value = source.read_node("plate", *first)
        assert value == {"state": "boundary", "surface_refs": [0, 1]}
        value["surface_refs"].clear()
        value["state"] = "empty"
        for address in (second, first):
            recovered = source.read_node("plate", *address)
            assert recovered == {"state": "boundary", "surface_refs": [0, 1]}
            assert material.read_node("plate", *address) == {"state": "boundary"}
        info = store._surface_leaf.cache_info()
        assert (info.hits, info.misses, info.currsize) == (1, 1, 1)
        node = store.read_octree_node(ref, "plate", *second, include_surface=True, surface_offset=1, surface_limit=1)
        assert node["node"]["surface"]["face_ids"] == [1]
        assert source.read_node("plate", *second)["surface_refs"] == [0, 1]


@pytest.mark.parametrize("pitch", [4., 2.], ids=["row", "brick"])
def test_long_candidate_list_uses_original_node_and_returns_every_face(pitch):
    scene = trimesh.Scene()
    scene.add_geometry(trimesh.creation.icosphere(subdivisions=2), node_name="surface")
    faces = {}
    asset = voxelize_glb(scene.export(file_type="glb"), pitch, surface_faces=faces)
    with closing(BranchStore()) as store:
        ref = asset["asset_ref"]
        store.put_asset(ref, asset, surface_faces=faces)
        nodes = asset["parts"][0]["octree"]["nodes"]
        leaf = max(nodes, key=lambda n: len(n.get("surface_refs", ())))
        refs = leaf["surface_refs"]
        assert len(json.dumps(refs, separators=(",", ":"))) > 128
        rows = store.db.execute("SELECT face_ids FROM octree_surface_refs WHERE depth=? AND morton=?",
                                (leaf["depth"], leaf["morton"])).fetchone()
        if pitch == 4.:
            assert json.loads(rows[0]) == refs
        else:
            assert rows is None
            assert store.db.execute("SELECT count(*) FROM octree_brick_pages").fetchone() == (1,)
        index = store.indexed_asset(ref, RLock(), include_surface=True)
        before = store._surface_leaf.cache_info()
        for _ in range(2):
            assert index.read_node("surface", leaf["depth"], leaf["morton"]) == {"state": "boundary", "surface_refs": refs}
        assert store._surface_leaf.cache_info() == before


def test_surface_evidence_pool_is_bounded_and_cleared_on_rollback_and_close():
    with closing(BranchStore()) as store:
        pool = store._surface_leaf
        with pytest.raises(RuntimeError, match="roll back"):
            with store.atomic():
                for face_id in range(pool.cache_info().maxsize + 1):
                    pool(1, "boundary", f"[{face_id}]")
                assert pool.cache_info().currsize == pool.cache_info().maxsize == 128
                raise RuntimeError("roll back")
        assert pool.cache_info().currsize == 0
        pool(1, "boundary", "[0]")
    assert pool.cache_info().currsize == 0
