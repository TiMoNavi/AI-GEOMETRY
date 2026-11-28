"""Compact curved boundaries keep canonical source faces and Morton addresses."""

from base64 import b64encode
from contextlib import closing
from copy import deepcopy
from threading import RLock
import json
import zlib

import pytest
import trimesh

from angrid.core.errors import WorldError
from angrid.geometry.assets.boundary_blocks import MAX_PAGE_BYTES, decode_page
from angrid.geometry.io.glb_voxelization import voxelize_glb
from angrid.persistence.document_format import validate_geometry
from angrid.persistence.store import BranchStore


def test_boundary_pages_index_addresses_and_upload_validation(tmp_path):
    mesh = trimesh.creation.icosphere(subdivisions=2)
    mesh.apply_scale([1.01, .99, 1.0])
    scene = trimesh.Scene()
    scene.add_geometry(mesh, node_name="anonymous")
    blob = scene.export(file_type="glb")
    faces = {}
    asset = voxelize_glb(blob, .1, surface_faces=faces)
    ref = asset["asset_ref"]
    path = tmp_path / "boundary.angrid"
    with closing(BranchStore(path)) as store:
        store.put_geometry_blob(asset["source_blob_ref"], blob)
        store.put_asset(ref, asset, surface_faces=faces)
    with closing(BranchStore(path)) as store:
        assert store.get_asset(ref) == asset
        validate_geometry(store)
        physical = json.loads(store.db.execute("SELECT manifest FROM assets").fetchone()[0])
        assert len(physical["parts"][0]["octree"]["boundary_blocks"]) > 0
        index = store.indexed_asset(ref, RLock(), include_surface=True)
        occupied = store.indexed_asset(ref, RLock(), include_surface=False)
        nodes = asset["parts"][0]["octree"]["nodes"]
        expected = {(n["depth"], n["morton"]): {k: v for k, v in n.items() if k not in ("depth", "morton")}
                    for n in nodes}
        addresses = {(0, 0)}
        for (d, m), node in expected.items():
            if "child_mask" in node:
                addresses.update((d + 1, 8 * m + i) for i in range(8))
        for depth, morton in addresses:
            node = expected.get((depth, morton))
            assert index.read_node("anonymous", depth, morton) == node
            state = {k: v for k, v in node.items() if k != "surface_refs"} if node else None
            assert occupied.read_node("anonymous", depth, morton) == state
        # Legacy canonical manifest with a derived compact index, as after a lazy rebuild.
        store.db.execute("UPDATE assets SET manifest=?", (json.dumps(asset),))
        validate_geometry(store)
        store.db.execute("UPDATE assets SET manifest=?", (json.dumps(physical),))
        altered = deepcopy(physical)
        altered["parts"][0]["octree"]["boundary_blocks"][0]["data"] = "abcd"
        store.db.execute("UPDATE assets SET manifest=?", (json.dumps(altered),))
        with pytest.raises(WorldError, match="boundary block"):
            store.get_asset(ref)
        store.db.execute("UPDATE assets SET manifest=?", (json.dumps(physical),))
        store.db.execute("DELETE FROM octree_boundary_blocks")
        with pytest.raises(WorldError, match="boundary block index differs"):
            validate_geometry(store)


def test_oversize_and_trailing_page_data_rejected():
    oversized = zlib.compress(b" " * (MAX_PAGE_BYTES + 1))
    trailing = zlib.compress(json.dumps([None] * 72).encode()) + b"extra"
    for payload in (oversized, trailing):
        with pytest.raises(WorldError, match="boundary block"):
            decode_page(b64encode(payload).decode("ascii"))
