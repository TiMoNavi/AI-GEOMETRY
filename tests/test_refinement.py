from copy import deepcopy
import unittest

from angrid.importers import import_model
from angrid.geometry.editing.refinement import refine_region
from angrid.geometry.assets.cell_refinement import split_boundary_cell
from angrid.geometry.assets.source_mesh import load_source_part_mesh
from angrid.geometry.assets.voxel_assets import _cell_bounds, validate_voxel_asset
from angrid.core.errors import WorldError


class AdaptiveRefinementTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.asset, cls.source = import_model(
            "GLTF/AI_Geometry_Input.glb", voxel_size_m=0.25, part_ids=["A002"]
        )
        cls.part = cls.asset["parts"][0]
        cls.leaf = next(node for node in cls.part["octree"]["nodes"]
                        if node.get("state") == "boundary")
        cls.lower, cls.upper = _cell_bounds(
            cls.part["octree"], cls.leaf["depth"], cls.leaf["morton"]
        )
        cls.point = tuple(a + 0.25 * (b - a) for a, b in zip(cls.lower, cls.upper))

    def test_roi_refines_only_intersecting_boundary_and_reports_budget(self):
        refined, report = refine_region(
            self.asset, self.source, self.part["part_id"],
            [self.point, self.point], target_cell_size_m=0.01, max_child_tests=8,
        )
        self.assertEqual(report["child_tests_charged"], 8)
        self.assertEqual(report["splits"], 1)
        self.assertEqual(report["stop_reason"], "child_test_budget")
        self.assertFalse(report["met_surface_resolution"])
        self.assertEqual(len(report["unresolved_boundary_leaves"]), 1)
        self.assertNotEqual(refined["asset_ref"], self.asset["asset_ref"])
        validate_voxel_asset(refined)

    def test_roi_reaches_requested_surface_leaf_width(self):
        refined, report = refine_region(
            self.asset, self.source, self.part["part_id"],
            [self.point, self.point], target_cell_size_m=0.125, max_child_tests=8,
        )
        self.assertTrue(report["met_surface_resolution"])
        self.assertEqual(report["splits"], 1)
        self.assertEqual(report["visited_nodes"], 33)
        self.assertAlmostEqual(report["max_boundary_cell_size_m"], 0.125)
        self.assertEqual(report["unresolved_boundary_leaves"], [])
        validate_voxel_asset(refined)

    def test_zero_budget_leaves_source_asset_unchanged(self):
        refined, report = refine_region(
            self.asset, self.source, self.part["part_id"],
            [self.point, self.point], target_cell_size_m=0.01, max_child_tests=0,
        )
        self.assertIs(refined, self.asset)
        self.assertEqual(refined["asset_ref"], self.asset["asset_ref"])
        self.assertEqual(report["child_tests_charged"], 0)
        self.assertEqual(report["stop_reason"], "child_test_budget")

    def test_triangle_budget_stops_before_clipping_and_preserves_candidate_leaf(self):
        refined, report = refine_region(
            self.asset, self.source, self.part["part_id"],
            [self.point, self.point], target_cell_size_m=0.01,
            max_child_tests=8, max_triangle_tests=0,
        )
        self.assertIs(refined, self.asset)
        self.assertEqual(report["stop_reason"], "triangle_test_budget")
        self.assertEqual(report["triangle_tests_charged"], 0)
        self.assertEqual(report["child_tests_charged"], 8)
        self.assertEqual(len(report["unresolved_boundary_leaves"]), 1)

    def test_region_outside_root_does_not_refine(self):
        refined, report = refine_region(
            self.asset, self.source, self.part["part_id"],
            [[100, 100, 100], [101, 101, 101]],
            target_cell_size_m=0.001, max_child_tests=80,
        )
        self.assertIs(refined, self.asset)
        self.assertEqual(report["splits"], 0)
        self.assertTrue(report["met_surface_resolution"])
        self.assertEqual(report["stop_reason"], "target_cell_size_reached")

    def test_invalid_region_and_budget_are_rejected(self):
        with self.assertRaisesRegex(WorldError, "region_m"):
            refine_region(self.asset, self.source, self.part["part_id"], [[1, 0, 0], [0, 0, 0]],
                          target_cell_size_m=0.01, max_child_tests=8)
        with self.assertRaisesRegex(WorldError, "max_child_tests"):
            refine_region(self.asset, self.source, self.part["part_id"], [self.point, self.point],
                          target_cell_size_m=0.01, max_child_tests=True)

    def test_cell_split_returns_eight_classifications_without_mutating_asset(self):
        import numpy as np

        original_tree = deepcopy(self.part["octree"])
        mesh = load_source_part_mesh(self.source, self.asset, self.part)
        triangles = mesh.triangles
        result = split_boundary_cell(
            self.part["octree"], self.leaf, triangles,
            triangles.min(axis=1), triangles.max(axis=1),
            classify_clear_point=lambda _point: "solid",
        )

        self.assertIsNone(result["stop_reason"])
        self.assertEqual(result["child_tests"], 8)
        self.assertEqual(len(result["children"]), 8)
        self.assertEqual([child["morton"] for child in result["children"]],
                         [self.leaf["morton"] * 8 + i for i in range(8)])
        self.assertTrue(all(child["depth"] == self.leaf["depth"] + 1 for child in result["children"]))
        self.assertTrue(all(child["state"] in {"boundary", "solid"} for child in result["children"]))
        self.assertGreaterEqual(result["triangle_tests_charged"], result["triangle_tests_evaluated"])
        self.assertTrue(all("surface_refs" in child for child in result["children"]
                            if child["state"] == "boundary"))
        self.assertTrue(np.array_equal(triangles, mesh.triangles))
        self.assertEqual(self.part["octree"], original_tree)

    def test_cell_split_triangle_budget_stop_has_no_partial_children(self):
        mesh = load_source_part_mesh(self.source, self.asset, self.part)
        triangles = mesh.triangles
        result = split_boundary_cell(
            self.part["octree"], self.leaf, triangles,
            triangles.min(axis=1), triangles.max(axis=1), triangle_budget=0,
        )

        self.assertEqual(result["stop_reason"], "triangle_test_budget")
        self.assertEqual(result["child_tests"], 8)
        self.assertEqual(result["triangle_tests_charged"], 0)
        self.assertEqual(result["triangle_tests_evaluated"], 0)
        self.assertIsNone(result["children"])

    def test_cell_split_reference_budget_returns_classified_but_uncommittable_children(self):
        mesh = load_source_part_mesh(self.source, self.asset, self.part)
        triangles = mesh.triangles
        result = split_boundary_cell(
            self.part["octree"], self.leaf, triangles,
            triangles.min(axis=1), triangles.max(axis=1),
            existing_surface_refs=len(self.leaf["surface_refs"]), max_surface_refs=0,
        )

        self.assertEqual(result["stop_reason"], "asset_reference_budget")
        self.assertEqual(len(result["children"]), 8)
        self.assertGreater(result["triangle_tests_evaluated"], 0)


if __name__ == "__main__":
    unittest.main()
