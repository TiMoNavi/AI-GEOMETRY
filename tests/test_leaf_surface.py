from copy import deepcopy
from contextlib import closing
from hashlib import sha256
from io import BytesIO
import unittest
from unittest.mock import patch

import trimesh

from angrid.application.session import Session
from angrid.geometry.assets.voxel_assets import _asset_digest, validate_voxel_asset
from angrid.geometry.queries.leaf_surface import read_leaf_surface_patches
from angrid.core.errors import WorldError


IDENTITY = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]


def _make_asset(mesh, tree, refs):
    scene = trimesh.Scene()
    scene.add_geometry(mesh, geom_name="surface", node_name="surface")
    source = scene.export(file_type="glb")
    loaded = trimesh.load_scene(BytesIO(source), file_type="glb", resolver={},
                                merge_primitives=True, skip_materials=True, process=False)
    node_name = next(iter(loaded.graph.nodes_geometry))
    transform, geometry_name = loaded.graph[node_name]
    for node in tree["nodes"]:
        if node.get("state") == "boundary":
            node["surface_refs"] = refs[(node["depth"], node["morton"])]

    source_hash = sha256(source).hexdigest()
    part = {
        "part_id": "surface",
        "source_node": node_name,
        "source_mesh": geometry_name,
        "source_node_to_scene": transform.reshape(-1).tolist(),
        "triangle_count": len(mesh.faces),
        "surface_evidence": {
            "representation": "source_triangle_candidates",
            "method": "subtriangle_aabb_overlap_v2",
            "candidate_coverage": "conservative",
            "face_index_space": "normalized_part_triangle_order",
            "coordinate_space": "asset_local",
        },
        "closed_mesh": False,
        "occupancy_semantics": "observed_surface",
        "bounds_m": {"min": [0, 0, 0], "max": [1, 1, 1]},
        "octree": tree,
    }
    asset = {
        "asset_format": 2,
        "kind": "voxel_octree",
        "unit": "m",
        "up_axis": "Z",
        "source": {
            "format": "glTF 2.0 binary",
            "path": "test-fixture.glb",
            "sha256": source_hash,
            "source_to_asset": IDENTITY,
        },
        "source_blob_ref": "sha256:" + source_hash,
        "voxel_size_m": 1.0,
        "finest_cell_size_m": tree["root_size_m"] / (2 ** tree["max_depth"]),
        "bounds_m": {"min": [0, 0, 0], "max": [1, 1, 1]},
        "voxel_bounds_m": {"min": [0, 0, 0], "max": [1, 1, 1]},
        "parts": [part],
        "import_report": {
            "part_count": 1, "triangle_count": len(mesh.faces), "voxel_count": 1,
            "solid_part_count": 0, "surface_only_part_count": 1,
        },
    }
    asset["asset_ref"] = _asset_digest(asset)
    validate_voxel_asset(asset)
    return asset, source


def _root_tree():
    return {
        "origin_m": [0.0, 0.0, 0.0],
        "cell_size_m": 1.0,
        "finest_cell_size_m": 1.0,
        "summary_resolution_m": 1.0,
        "max_depth": 0,
        "root_size_m": 1.0,
        "dimensions_cells": [1, 1, 1],
        "default_leaf_state": "unknown",
        "nodes": [{"depth": 0, "morton": 0, "state": "boundary"}],
        "occupied_cells": 1,
        "solid_cells": 0,
        "boundary_cells": 1,
    }


class LeafSurfaceTests(unittest.TestCase):
    def test_plane_angle_uses_positive_area_leaf_patches_at_the_requested_snapshot(self):
        mesh = trimesh.Trimesh(vertices=[[.1, .1, .5], [.8, .1, .5], [.1, .8, .5],
                                        [1, 1, 1], [2, 1, 1], [1, 2, 1]],
                               faces=[[0, 1, 2], [3, 4, 5]], process=False)
        asset, blob = _make_asset(mesh, _root_tree(), {(0, 0): [0, 1]})
        world = {"format_version": 2, "version": 0, "parent_version": None, "cell_size_m": 1,
                 "unit": "m", "up_axis": "Z", "entities": []}
        with closing(Session(world)) as session:
            session._store.put_geometry_blob(asset["source_blob_ref"], blob)
            session._store.put_asset(asset["asset_ref"], asset)
            def call(name, **args):
                return session.invoke(name, args, expected_revision=session.revision)
            for name in ("fixed", "moving"):
                reply = call("instantiate_geometry_asset", entity_id=name, asset_ref=asset["asset_ref"],
                             translation_m=[1, 2, 3], base_version=session.world["version"])
                self.assertEqual(reply["status"], "ok")
            a = {"part_id": "surface", "depth": 0, "morton": 0, "face_id": 0, "entity_id": "fixed"}
            b = {**a, "entity_id": "moving"}
            self.assertEqual(call("geometry-rotate", ids=["moving"], pivot_m=[1, 2, 3], axis="x",
                                  angle_deg=115, base_version=2)["status"], "ok")
            name = "geometry-measure-plane-angle"
            result = call(name, surface_a=a, surface_b=b)["result"]
            self.assertAlmostEqual(result["angle_deg"], 65)
            self.assertEqual(result["surface_b"]["patch_dimension"], 2)
            self.assertEqual(call(name, surface_a=a, surface_b=b, branch="main", step=2)["result"]["angle_deg"], 0)
            for face in (1, 2, None):
                self.assertEqual(call(name, surface_a=a, surface_b={**b, "face_id": face})["status"], "failed")

    def test_pages_filter_more_than_4096_source_face_candidates(self):
        vertices = [[x / 50, y / 50, .5] for y in range(51) for x in range(51)]
        faces = []
        for y in range(50):
            for x in range(50):
                lower_left = y * 51 + x
                lower_right = lower_left + 1
                upper_left = lower_left + 51
                upper_right = upper_left + 1
                faces.extend([[lower_left, lower_right, upper_right],
                              [lower_left, upper_right, upper_left]])
        mesh = trimesh.Trimesh(vertices=vertices, faces=faces, process=False)
        asset, source = _make_asset(mesh, _root_tree(), {(0, 0): list(range(5000))})

        patches = []
        offset = 0
        while True:
            page = read_leaf_surface_patches(asset, source, "surface", 0, 0, offset=offset)
            self.assertEqual(page["candidate_count"], 5000)
            self.assertEqual(page["evidence"]["patch_coverage"], "complete_for_source_mesh")
            patches.extend(item["face_id"] for item in page["patches"])
            if page["page_complete"]:
                self.assertIsNone(page["next_offset"])
                break
            self.assertEqual(page["next_offset"], offset + page["scanned_count"])
            offset = page["next_offset"]
        self.assertEqual(patches, list(range(5000)))

    def test_coarse_and_fine_neighbours_both_keep_the_shared_face(self):
        mesh = trimesh.Trimesh(
            vertices=[[.5, .05, .05], [.5, .2, .05], [.5, .05, .2]],
            faces=[[0, 1, 2]],
            process=False,
        )
        tree = {
            "origin_m": [0.0, 0.0, 0.0],
            "cell_size_m": 1.0,
            "finest_cell_size_m": .25,
            "summary_resolution_m": 1.0,
            "max_depth": 2,
            "root_size_m": 1.0,
            "dimensions_cells": [1, 1, 1],
            "default_leaf_state": "unknown",
            "nodes": [
                {"depth": 0, "morton": 0, "child_mask": 3},
                {"depth": 1, "morton": 0, "child_mask": 2},
                {"depth": 1, "morton": 1, "state": "boundary"},
                {"depth": 2, "morton": 1, "state": "boundary"},
            ],
            "occupied_cells": 2,
            "solid_cells": 0,
            "boundary_cells": 2,
        }
        asset, source = _make_asset(mesh, tree, {(1, 1): [0], (2, 1): [0]})
        coarse = read_leaf_surface_patches(asset, source, "surface", 1, 1)
        fine = read_leaf_surface_patches(asset, source, "surface", 2, 1)
        self.assertEqual(coarse["address"]["lower_m"][0], fine["address"]["upper_m"][0])
        self.assertEqual(coarse["patches"], fine["patches"])
        self.assertEqual(coarse["patches"][0]["dimension"], 2)

    def test_legacy_coverage_and_input_errors(self):
        mesh = trimesh.Trimesh(
            vertices=[[.1, .1, .5], [.9, .1, .5], [.1, .9, .5]],
            faces=[[0, 1, 2]],
            process=False,
        )
        asset, source = _make_asset(mesh, _root_tree(), {(0, 0): [0]})
        legacy = deepcopy(asset)
        legacy["parts"][0]["surface_evidence"] = {
            "representation": "source_triangle_candidates",
            "method": "voxel_subdivision_vertex_hits_v1",
            "face_index_space": "normalized_part_triangle_order",
            "coordinate_space": "asset_local",
        }
        legacy["asset_ref"] = _asset_digest(legacy)
        result = read_leaf_surface_patches(legacy, source, "surface", 0, 0)
        self.assertEqual(result["evidence"]["candidate_coverage"], "unverified_subset")
        self.assertEqual(result["evidence"]["patch_coverage"], "referenced_candidates_only")
        for options in [{"offset": True}, {"offset": 2}, {"limit": 0}, {"limit": 257}]:
            with self.subTest(options=options), self.assertRaises(WorldError):
                read_leaf_surface_patches(asset, source, "surface", 0, 0, **options)

    def test_public_cell_surface_reads_only_the_requested_indexed_address(self):
        mesh = trimesh.creation.box(extents=[.4, .4, .4])
        mesh.apply_translation([.25, .25, .25])
        tree = _root_tree()
        tree.update(max_depth=1, finest_cell_size_m=.5, nodes=[
            {"depth": 0, "morton": 0, "child_mask": 3},
            {"depth": 1, "morton": 0, "state": "boundary"},
            {"depth": 1, "morton": 1, "state": "unknown"},
        ])
        asset, blob = _make_asset(mesh, tree, {(1, 0): list(range(len(mesh.faces)))})
        world = {"format_version": 2, "version": 0, "parent_version": None, "cell_size_m": 1,
                 "unit": "m", "up_axis": "Z", "entities": []}
        expected = read_leaf_surface_patches(asset, blob, "surface", 1, 0, offset=1, limit=2)
        with closing(Session(world)) as session:
            store = session._store
            store.put_geometry_blob(asset["source_blob_ref"], blob)
            store.put_asset(asset["asset_ref"], asset)
            placed = session.invoke("instantiate_geometry_asset", {
                "base_version": 0, "asset_ref": asset["asset_ref"], "entity_id": "box",
                "translation_m": [6, 7, 8]}, expected_revision=session.revision)
            self.assertEqual(placed["status"], "ok")
            with (patch.object(store, "get_asset", side_effect=AssertionError("full manifest read")),
                  patch.object(store, "_cached_node", wraps=store._cached_node) as reads):
                reply = session.invoke("geometry-read-cell-surface", {
                    "entity_id": "box", "part_id": "surface", "depth": 1, "morton": 0, "offset": 1, "limit": 2})
                self.assertEqual(reply["status"], "ok", reply.get("error"))
                reads.assert_called_once()
                self.assertEqual(reads.call_args.args[1:], (1, 0, True))
            result = reply["result"]
            self.assertEqual({key: result[key] for key in expected}, expected)
            self.assertEqual((result["step"], result["translation_m"], result["asset_ref"]),
                             (placed["result"]["step"]["step"], [6, 7, 8], asset["asset_ref"]))


if __name__ == "__main__":
    unittest.main()
