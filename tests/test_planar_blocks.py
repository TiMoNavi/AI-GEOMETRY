from copy import deepcopy
from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock
import unittest

from angrid.core.errors import WorldError
from angrid.geometry.assets.planar_blocks import block_node, encode_tree, expand_tree
from angrid.geometry.assets.voxel_assets import MAX_TOTAL_VOXELS
from angrid.geometry.assets.voxel_assets import _cell_bounds, resolve_octree_address, validate_voxel_asset
from angrid.geometry.editing.refinement import refine_region
from angrid.importers.gltf import import_glb
from angrid.persistence.document_format import validate_geometry
from angrid.persistence.store import BranchStore


def layered_tree(axis, *, with_hole=False):
    # A mixed-depth slab has an explicit solid half, boundary slices with
    # different source faces, and implicit empty space outside its far side.
    nodes = []
    def build(depth, key, corner, width):
        i = corner[axis]
        if i < 4 and i + width <= 4:
            value = {"state": "solid"}
        elif i >= 6:
            return False
        elif width == 1:
            if with_hole and corner[(axis + 1) % 3] == 3:
                return False
            value = {"state": "boundary", "surface_refs": [i, i + 3]}
        else:
            half = width // 2
            mask = 0
            for octant in range(8):
                child_corner = [corner[j] + ((octant >> j) & 1) * half for j in range(3)]
                if build(depth + 1, key * 8 + octant, child_corner, half):
                    mask |= 1 << octant
            if not mask:
                return False
            value = {"child_mask": mask}
        nodes.append({"depth": depth, "morton": key, **value})
        return True
    build(0, 0, [0, 0, 0], 8)
    return {"max_depth": 3, "default_leaf_state": "empty",
            "nodes": sorted(nodes, key=lambda n: (n["depth"], n["morton"]))}


class TestPlanarBlocks(unittest.TestCase):
    def test_exact_direct_reads_and_round_trip_on_all_axes(self):
        for axis in range(3):
            with self.subTest(axis=axis):
                tree = layered_tree(axis)
                compact = json.loads(json.dumps(encode_tree(tree)))
                self.assertEqual(len(compact["nodes"]), 1)
                block, = compact["planar_blocks"]
                self.assertEqual(block["axis"], axis)
                self.assertEqual(expand_tree(compact), tree)
                expected = {(node["depth"], node["morton"]): node for node in tree["nodes"]}
                for depth in range(tree["max_depth"] + 1):
                    for code in range(1 << (3 * depth)):
                        self.assertEqual(block_node(block, depth, code), expected.get((depth, code)))
                        sample = block_node(block, depth, code, include_surface=False)
                        if sample is not None:
                            self.assertNotIn("surface_refs", sample)

    def test_hole_and_single_different_face_list_survive_compression(self):
        tree = layered_tree(2, with_hole=True)
        leaf = next(node for node in tree["nodes"] if "surface_refs" in node)
        leaf["surface_refs"] = [127]
        compact = encode_tree(tree)
        self.assertLess(len(compact["nodes"]), len(tree["nodes"]))
        self.assertEqual(expand_tree(compact), tree)
        # Returned manifests are editable per-cell even when encoded leaves share a profile.
        restored = expand_tree(compact)
        leaves = [n for n in restored["nodes"] if n.get("surface_refs") == [4, 7]]
        leaves[0]["surface_refs"].append(222)
        self.assertEqual(leaves[1]["surface_refs"], [4, 7])
        self.assertEqual(expand_tree(compact), tree)

    def test_bad_layers_addresses_and_expansion_budget(self):
        compact = encode_tree(layered_tree(2))
        bad_candidates = []
        for profile in ([[None, None]], [None, None], [{}, {}],
                        [{"state": "boundary", "surface_refs": [2, 1]}, None]):
            bad = deepcopy(compact)
            bad["planar_blocks"][0]["profile"] = profile
            bad_candidates.append(bad)
        bad = deepcopy(compact)
        bad["nodes"].append({"depth": 1, "morton": 0, "state": "solid"})
        bad_candidates.append(bad)
        bad = deepcopy(compact)
        bad["planar_blocks"][0]["depth"] = 10**9
        bad_candidates.append(bad)
        bad = deepcopy(compact)
        bad["max_depth"] = 17
        profile = {"state": "solid"}
        for _ in range(17):
            profile = [None, profile]
        self.assertGreater(4 ** 17, MAX_TOTAL_VOXELS)
        bad["planar_blocks"][0]["profile"] = profile
        bad_candidates.append(bad)
        for bad in bad_candidates:
            with self.assertRaises(WorldError):
                expand_tree(bad)

    def test_reopened_window_wall_virtual_addresses_and_local_refinement(self):
        part_id = "C003"
        asset, source = import_glb("GLTF/AI_Geometry_Input.glb", .25, [part_id])
        ref = asset["asset_ref"]
        tree = asset["parts"][0]["octree"]
        compact = encode_tree(tree)
        self.assertGreater(len(compact["planar_blocks"]), 1)
        by_key = {(n["depth"], n["morton"]): n for n in tree["nodes"]}
        stored = {(n["depth"], n["morton"]) for n in compact["nodes"]}
        leaf = next(n for key, n in by_key.items() if key not in stored and n.get("state") == "boundary")
        address = leaf["depth"], leaf["morton"]
        raw_nodes = {key: {k: v for k, v in n.items() if k not in ("depth", "morton")}
                     for key, n in by_key.items()}
        occupancy = {key: {k: v for k, v in n.items() if k != "surface_refs"}
                     for key, n in raw_nodes.items()}

        with TemporaryDirectory() as directory:
            path = Path(directory) / "wall.angrid"
            with closing(BranchStore(path)) as store:
                store.put_geometry_blob(asset["source_blob_ref"], source)
                store.put_asset(ref, asset)
                block_count, = store.db.execute("SELECT count(*) FROM octree_planar_blocks").fetchone()
                self.assertEqual(block_count, len(compact["planar_blocks"]))
            with closing(BranchStore(path)) as store:
                restored = store.get_asset(ref)
                self.assertEqual(validate_voxel_asset(restored), asset)
                indexed = store.indexed_asset(ref, RLock(), include_surface=True)
                # Check every branch octant, including implicit air in the opening.
                addresses = {(0, 0)}
                for (depth, morton), n in by_key.items():
                    if "child_mask" in n:
                        addresses.update((depth + 1, 8 * morton + i) for i in range(8))
                for depth, morton in sorted(addresses):
                    self.assertEqual(indexed.read_node(part_id, depth, morton), raw_nodes.get((depth, morton)))
                    expected = resolve_octree_address(ref, part_id, tree, occupancy.get, depth, morton)
                    self.assertEqual(store.read_octree_node(ref, part_id, depth, morton), expected)
                low, high = _cell_bounds(tree, *address)
                centre = [(a + b) / 2 for a, b in zip(low, high)]
                edited, result = refine_region(restored, source, part_id, [centre, centre],
                                               target_cell_size_m=.125, max_child_tests=8)
                self.assertEqual(result["splits"], 1)
                self.assertNotEqual(edited["asset_ref"], ref)
                store.put_asset(edited["asset_ref"], edited)
            with closing(BranchStore(path)) as store:
                self.assertEqual(store.get_asset(ref), asset)
                self.assertEqual(validate_voxel_asset(store.get_asset(edited["asset_ref"])), edited)
                edited_index = store.indexed_asset(edited["asset_ref"], RLock(), include_surface=True)
                for key, node in raw_nodes.items():
                    if key != address:
                        self.assertEqual(edited_index.read_node(part_id, *key), node)
                self.assertNotEqual(edited_index.read_node(part_id, *address), raw_nodes[address])

    def test_upload_checks_missing_different_and_extra_planar_blocks(self):
        asset, source = import_glb("GLTF/AI_Geometry_Input.glb", .25, ["C003"])
        ref = asset["asset_ref"]
        with closing(BranchStore()) as store:
            store.put_geometry_blob(asset["source_blob_ref"], source)
            store.put_asset(ref, asset)
            validate_geometry(store)
            key, depth, morton, raw = store.db.execute("SELECT * FROM octree_planar_blocks LIMIT 1").fetchone()
            address = key, depth, morton
            store.db.execute("DELETE FROM octree_planar_blocks WHERE part=? AND depth=? AND morton=?", address)
            with self.assertRaisesRegex(WorldError, "planar block index differs"):
                validate_geometry(store)
            store.db.execute("INSERT INTO octree_planar_blocks VALUES (?,?,?,?)", (*address, raw))
            changed = json.loads(raw)
            changed["axis"] = (changed["axis"] + 1) % 3
            store.db.execute("UPDATE octree_planar_blocks SET body=? WHERE part=? AND depth=? AND morton=?",
                             (json.dumps(changed), *address))
            with self.assertRaisesRegex(WorldError, "planar block index differs"):
                validate_geometry(store)
            store.db.execute("UPDATE octree_planar_blocks SET body=? WHERE part=? AND depth=? AND morton=?",
                             (raw, *address))
            store.db.execute("INSERT INTO octree_planar_blocks VALUES (?,17,555,?)", (key, raw))
            with self.assertRaisesRegex(WorldError, "extra blocks"):
                validate_geometry(store)
            store.db.execute("DELETE FROM octree_planar_blocks WHERE part=? AND depth=17", (key,))

            # Pre-index files retain their full canonical manifest during lazy index rebuild.
            store.db.execute("UPDATE assets SET manifest=? WHERE id=?", (json.dumps(asset), ref))
            validate_geometry(store)
