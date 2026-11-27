import unittest

from angrid.importers import import_model, refine_region, validate_voxel_asset
from angrid.importers.gltf import _cell_bounds
from angrid.world import WorldError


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


if __name__ == "__main__":
    unittest.main()
