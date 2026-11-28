import unittest

from angrid.geometry.queries.leaf_surface import read_leaf_surface_patches
from angrid.geometry.assets.native_geometry import generate_plate_asset
from angrid.geometry.queries.surface_levels import survey_surface_levels


class SurfaceLevelTests(unittest.TestCase):
    def test_levels_are_source_events_and_leaf_witness_is_replayable(self):
        asset = generate_plate_asset(width_m=2, depth_m=3, thickness_m=1, voxel_size_m=.5)
        result = survey_surface_levels(asset, b"", "plate")
        self.assertTrue(result["complete"])
        bottom, top = result["levels"]
        self.assertEqual([bottom["level_m"], top["level_m"]], [0, 1])
        self.assertTrue(bottom["negative_face_ids"] and top["positive_face_ids"])
        for row in result["levels"]:
            witness = row["witness"]
            leaf = read_leaf_surface_patches(asset, b"", "plate", witness["depth"], witness["morton"])
            self.assertIn(witness["face_id"], {patch["face_id"] for patch in leaf["patches"]})
        slab = survey_surface_levels(asset, b"", "plate", axis="x", range_m=[.1, .9])
        self.assertTrue(slab["complete"])
        self.assertEqual(slab["levels"], [])
        self.assertGreater(slab["pruned_cells"], 0)
        for budget in ({"max_cells": 1}, {"triangle_budget": 1}):
            partial = survey_surface_levels(asset, b"", "plate", **budget)
            self.assertFalse(partial["complete"])
            self.assertIsNotNone(partial["next_cell"])
