from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import trimesh

from angrid.importers import import_model
from angrid.geometry.queries.projected_distance import (
    query_asset_projected_distance,
    query_projected_distance,
)
from angrid.core.errors import WorldError
from angrid.geometry.assets.voxel_assets import _asset_digest


ROOT = Path(__file__).resolve().parents[1]
MODEL = ROOT / "competition" / "AI-Geometry-Models" / "GLTF" / "AI_Geometry_Input.glb"


def triangle_at_y(y, face_id=0):
    return [[0, y, 0], [1, y, 0], [0, y + 1, 1]], face_id


class ProjectedDistanceTests(unittest.TestCase):
    def test_distance_exactly_one_metre_meets_inclusive_threshold(self):
        triangle, face_id = triangle_at_y(1)
        result = query_projected_distance(
            [triangle], [face_id], [[0, 0], [1, 0]], 1, source_complete=True,
        )
        self.assertEqual(result["distance_interval_m"], [1, 1])
        self.assertTrue(result["distance_exact"])
        self.assertTrue(result["meets_threshold"])
        self.assertEqual(result["verdict"], "meets_threshold")
        self.assertEqual(result["witness"]["face_id"], 0)
        self.assertEqual(result["witness"]["triangle_point_xy_m"], [0, 1])
        self.assertEqual(result["witness"]["gate_point_xy_m"], [0, 0])
        self.assertEqual(result["coordinate_space"], "asset_local")

    def test_gate_inside_or_crossing_a_projection_has_zero_distance(self):
        triangle = [[0, 0, 0], [2, 0, 0], [0, 2, 2]]
        result = query_projected_distance(
            [triangle], [8], [[.25, .25], [1, 1]], 0, source_complete=True,
        )
        self.assertEqual(result["distance_interval_m"], [0, 0])
        self.assertTrue(result["meets_threshold"])
        self.assertEqual(result["stop_reason"], "projected_contact_witness")
        self.assertEqual(result["witness"]["triangle_point_xy_m"],
                         result["witness"]["gate_point_xy_m"])

        crossing = query_projected_distance(
            [triangle], [8], [[-1, .5], [2, .5]], 0, source_complete=True,
        )
        self.assertEqual(crossing["distance_interval_m"], [0, 0])
        self.assertEqual(crossing["witness"]["triangle_point_xy_m"],
                         crossing["witness"]["gate_point_xy_m"])
        self.assertEqual(crossing["witness"]["triangle_point_xy_m"], [1.5, .5])

    def test_triangle_budget_returns_conservative_interval_and_unresolved_verdict(self):
        remote_wedge = [[0, .1, 0], [100, 100, 0], [101, 100, 0]]
        nearby_triangle = [[50, 1, 0], [51, 1, 0], [50, 2, 0]]
        result = query_projected_distance(
            [remote_wedge, nearby_triangle], [10, 11], [[50, 0], [51, 0]], 10,
            triangle_budget=1, source_complete=True,
        )
        lower, upper = result["distance_interval_m"]
        self.assertLessEqual(1, lower)
        self.assertGreater(upper, 10)
        self.assertFalse(result["distance_exact"])
        self.assertIsNone(result["meets_threshold"])
        self.assertEqual(result["verdict"], "undetermined")
        self.assertEqual(result["triangles_tested"], 1)
        self.assertEqual(result["stop_reason"], "triangle_budget_reached")
        self.assertEqual(result["witness"]["face_id"], 10)

    def test_incomplete_face_subset_keeps_a_zero_lower_bound(self):
        triangle, face_id = triangle_at_y(2)
        result = query_projected_distance(
            [triangle], [face_id], [[0, 0], [1, 0]], .5,
            source_complete=False,
        )
        self.assertEqual(result["distance_interval_m"], [0, 2])
        self.assertIsNone(result["meets_threshold"])
        self.assertEqual(result["stop_reason"], "candidate_subset_exhausted")

    def test_generic_triangle_list_requires_an_explicit_completeness_assertion(self):
        triangle, face_id = triangle_at_y(1)
        result = query_projected_distance([triangle], [face_id], [[0, 0], [1, 0]], .5)
        self.assertEqual(result["distance_interval_m"], [0, 1])
        self.assertIsNone(result["meets_threshold"])
        self.assertFalse(result["source_complete"])
        self.assertEqual(result["source_completeness_basis"], "caller_assertion")

    def test_translation_is_applied_before_xy_projection(self):
        triangle, face_id = triangle_at_y(0)
        result = query_projected_distance(
            [triangle], [face_id], [[5, 0], [6, 0]], 0,
            translation_m=[5, 0, 12], source_complete=True,
        )
        self.assertEqual(result["distance_interval_m"], [0, 0])
        self.assertEqual(result["translation_m"], [5, 0, 12])

    def test_degenerate_projected_triangle_is_a_line_or_point(self):
        line_triangle = [[0, 1, 0], [2, 1, 0], [1, 1, 1]]
        result = query_projected_distance(
            [line_triangle], [3], [[.5, 1], [1.5, 1]], 0, source_complete=True,
        )
        self.assertEqual(result["distance_interval_m"], [0, 0])
        point_triangle = [[1, 1, 0], [1, 1, 1], [1, 1, 2]]
        point_result = query_projected_distance(
            [point_triangle], [4], [[0, 1], [0, 1]], 1, source_complete=True,
        )
        self.assertEqual(point_result["distance_interval_m"], [1, 1])

    def test_asset_entry_verifies_source_hash_and_uses_full_stable_face_ids(self):
        asset, source_bytes = import_model(str(MODEL), voxel_size_m=.4, part_ids=["A002"])
        result = query_asset_projected_distance(
            asset, source_bytes, "A002", [[100, 100], [101, 100]], 1,
            triangle_budget=1,
        )
        self.assertEqual(result["coordinate_space"], "asset_local_source_triangles")
        self.assertEqual(result["source_triangle_count"], asset["parts"][0]["triangle_count"])
        self.assertEqual(result["triangles_available"], result["source_triangle_count"])
        self.assertEqual(result["triangles_tested"], 1)
        self.assertEqual(result["source_blob_sha256_verified"], asset["source"]["sha256"])
        self.assertEqual(result["source_completeness_basis"], "hash_verified_source_mesh_all_faces")
        self.assertEqual(result["triangles_preprocessed_for_bounds"], result["triangles_available"])
        with self.assertRaises(WorldError):
            query_asset_projected_distance(
                asset, source_bytes + b"x", "A002", [[0, 0], [1, 0]], 1,
                triangle_budget=1,
            )

    def test_asset_entry_measures_selected_parts_as_one_projected_union(self):
        near = trimesh.creation.box(extents=[1, 1, 1])
        far = trimesh.creation.box(extents=[1, 1, 1])
        near.apply_translation([0, 1, 0])
        far.apply_translation([0, 4, 0])
        scene = trimesh.Scene()
        scene.add_geometry(near, geom_name="near", node_name="near")
        scene.add_geometry(far, geom_name="far", node_name="far")
        with TemporaryDirectory(dir=MODEL.parent) as directory:
            source_path = Path(directory) / "two-parts.glb"
            source_path.write_bytes(scene.export(file_type="glb"))
            asset, source_bytes = import_model(str(source_path), voxel_size_m=.25)

        part = next(item for item in asset["parts"] if item["source_node"] == "near")
        bounds = part["bounds_m"]
        y = (bounds["min"][1] + bounds["max"][1]) / 2
        result = query_asset_projected_distance(
            asset, source_bytes, ["near", "far"],
            [[bounds["min"][0], y], [bounds["max"][0], y]], 0,
        )
        self.assertEqual(result["part_ids"], ["near", "far"])
        self.assertIsNone(result["part_id"])
        self.assertEqual(result["distance_interval_m"], [0, 0])
        self.assertIn(result["witness"]["part_id"], result["part_ids"])
        witness_part = next(item for item in asset["parts"]
                            if item["part_id"] == result["witness"]["part_id"])
        self.assertLess(result["witness"]["source_face_id"], witness_part["triangle_count"])

    def test_older_asset_without_certified_coverage_uses_direct_source_faces(self):
        asset, source = import_model(str(MODEL), voxel_size_m=.2, part_ids=["C040"])
        old = deepcopy(asset)
        old["parts"][0].pop("surface_evidence")
        old["asset_ref"] = _asset_digest(old)
        results = [query_asset_projected_distance(a, source, "C040", [[-.47, 0], [-.47, 1]], .47)
                   for a in (asset, old)]
        tree, direct = results
        self.assertEqual((tree["search_method"], direct["search_method"]), ("octree", "direct"))
        self.assertEqual(direct["visited_nodes"], 0)
        self.assertLess(tree["triangles_preprocessed_for_bounds"], direct["triangles_preprocessed_for_bounds"])
        self.assertEqual(tree["distance_interval_m"], direct["distance_interval_m"])
        self.assertTrue(tree["meets_threshold"])

    def test_invalid_inputs_are_rejected(self):
        triangle, _ = triangle_at_y(1)
        bad_calls = [
            lambda: query_projected_distance([], [], [[0, 0], [1, 0]], 1),
            lambda: query_projected_distance([triangle], [0, 0], [[0, 0], [1, 0]], 1),
            lambda: query_projected_distance([triangle], [0], [[0, 0]], 1),
            lambda: query_projected_distance([triangle], [0], [[0, 0], [1, 0]], -1),
            lambda: query_projected_distance([triangle], [0], [[0, 0], [1, 0]], 1,
                                             triangle_budget=0),
        ]
        for call in bad_calls:
            with self.subTest(call=call), self.assertRaises(WorldError):
                call()


if __name__ == "__main__":
    unittest.main()
