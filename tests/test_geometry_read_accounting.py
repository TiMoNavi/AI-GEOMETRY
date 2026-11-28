"""Per-call source and octree read receipts across snapshots and worker threads."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import unittest
from unittest.mock import patch

import trimesh

from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.world import read_json
from angrid.geometry.assets.source_mesh import load_source_part_mesh
from tests.test_geometry_projection_tool import import_mesh


class GeometryReadAccountingTests(unittest.TestCase):
    def setUp(self):
        self.session = Session(read_json(EMPTY_WORLD))
        self.addCleanup(self.session.close)

    def invoke(self, tool, args, **envelope):
        reply = self.session.invoke(tool, args, expected_revision=self.session.revision, **envelope)
        self.assertEqual(reply["status"], "ok", reply.get("error"))
        return reply["result"]

    def test_blob_size_scene_faces_part_faces_and_result_cache(self):
        scene = trimesh.Scene()
        scene.add_geometry(trimesh.creation.box(), geom_name="cube", node_name="cube")
        scene.add_geometry(trimesh.creation.icosphere(subdivisions=1), geom_name="ball", node_name="ball")
        _, asset = import_mesh(self.session, scene)
        cube = next(p["part_id"] for p in asset["parts"] if p["triangle_count"] == 12)
        args = {"entity_id": "measured", "part_id": cube}
        source_size = len(self.session._store.surface_bytes(asset))
        result = self.invoke("geometry-measure-surface-area", args)
        reads = result["geometry_reads"]
        self.assertEqual((reads["source_blob_reads"], reads["source_blob_bytes"]), (1, source_size))
        self.assertEqual((reads["source_scene_decodes"], reads["source_scene_faces_decoded"]), (1, 92))
        self.assertEqual((reads["source_part_mesh_loads"], result["source_triangle_reads"]), (1, 12))
        self.assertFalse(reads["surface_area_cache_hit"])
        again = self.invoke("geometry-measure-surface-area", args)
        self.assertEqual(again["geometry_reads"]["source_blob_reads"], 0)
        self.assertTrue(again["geometry_reads"]["surface_area_cache_hit"])
        self.assertEqual(again["geometry_basis"], result["geometry_basis"])

    def test_concurrent_source_and_voxel_queries_at_retained_snapshot(self):
        ref, asset = import_mesh(self.session, trimesh.creation.box())
        selection = {"entity_id": "measured", "part_id": asset["parts"][0]["part_id"]}
        old = self.session.head
        self.invoke("translate", {"ids": ["measured"], "delta": [1, 0, 0], "unit": "m",
                                  "base_version": self.session.world["version"]})
        barrier = Barrier(2)

        def observe(phase, **details):
            if phase == "compute":
                barrier.wait(timeout=5)

        with ThreadPoolExecutor(max_workers=2) as pool:
            left = pool.submit(self.invoke, "geometry-compare-cell-material",
                               {"left": selection, "right": selection, "step": old}, observe=observe)
            right = pool.submit(self.invoke, "geometry-measure-volume", {**selection, "method": "source_mesh"},
                                observe=observe)
            cell, source = left.result(), right.result()
        reads = cell["geometry_reads"]
        self.assertEqual(cell["step"], old)
        self.assertEqual(cell["left"]["selection"]["asset_ref"], ref)
        self.assertEqual((cell["source_triangle_reads"], reads["source_blob_reads"], reads["source_blob_bytes"]), (0, 0, 0))
        expected = sum(cell[key]["traversal"]["node_reads"] for key in ("left", "right"))
        self.assertEqual(reads["indexed_node_lookups"], expected)
        self.assertTrue(0 < reads["indexed_node_db_reads"] < expected)
        self.assertEqual(reads["kernel_work"]["pair_tests"], cell["pair_tests"])
        self.assertEqual(source["source_triangle_reads"], 12)
        self.assertEqual(source["geometry_reads"]["indexed_node_lookups"], 0)

    def test_requested_surface_and_automatic_fallback_are_distinct(self):
        sheet = trimesh.Trimesh(vertices=[[0, 0, 0], [1, 0, 0], [0, 1, 0]], faces=[[0, 1, 2]], process=False)
        ref, _ = import_mesh(self.session, sheet)
        self.invoke("instantiate_geometry_asset", {"asset_ref": ref, "entity_id": "other", "translation_m": [6, -2, 1],
                                                   "base_version": self.session.world["version"]})
        args = {"entity_a_id": "measured", "entity_b_id": "other"}
        explicit = self.invoke("query_entity_relation", {**args, "query_options": {"source_policy": "source_surface"}})
        self.assertEqual(explicit["geometry_reads"]["requested_source_policy"], "source_surface")
        self.assertEqual(explicit["geometry_reads"]["source_fallbacks"], [])
        default = self.invoke("query_entity_relation", args)
        self.assertIn(default["adaptive_fallback"], default["geometry_reads"]["source_fallbacks"])
        self.assertEqual(default["adaptive_fallback"]["reason"], "source_volume_not_certified")
        self.assertGreater(default["geometry_reads"]["indexed_node_lookups"], 0)

    def test_unexpected_source_read_inside_cell_query_is_observable(self):
        ref, asset = import_mesh(self.session, trimesh.creation.box())
        part = asset["parts"][0]
        selection = {"entity_id": "measured", "part_id": part["part_id"]}
        original_measure = self.session._measure_cells

        def additional_read(**args):
            operation = original_measure(**args)
            def measure():
                blob = self.session._store.surface_bytes(asset)
                if decode:
                    load_source_part_mesh(blob, asset, part)
                return operation()
            return measure

        for decode, expected_faces in ((False, None), (True, 12)):
            with self.subTest(decoded=decode), patch.object(self.session, "_measure_cells", additional_read):
                result = self.invoke("geometry-measure-cells", {"selection": selection})
                self.assertEqual(result["geometry_reads"]["source_blob_reads"], 1)
                self.assertEqual(result["source_triangle_reads"], expected_faces)

        manifest = self.session.invoke("read_geometry_asset", {"asset_ref": ref})
        self.assertEqual(manifest["result"], asset)
        self.assertEqual(manifest["geometry_reads"]["manifest_node_records_loaded"], len(part["octree"]["nodes"]))
