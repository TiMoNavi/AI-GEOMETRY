import math
from unittest import TestCase

from angrid.geometry.editing.planar_registration import match_planar_landmarks
from angrid.core.errors import WorldError


class PlanarRegistrationTests(TestCase):
    def test_shuffled_asymmetric_landmarks_recover_one_non_quarter_turn(self):
        source = [(7, 2), (9, 2), (7, 3)]
        angle = math.radians(37)
        target = [(math.cos(angle)*x - math.sin(angle)*y + 12,
                   math.sin(angle)*x + math.cos(angle)*y - 5) for x, y in source]
        result = match_planar_landmarks(source, [target[1], target[2], target[0]], 1e-10)
        self.assertTrue(result["candidates_complete"])
        self.assertEqual(result["permutations_tested"], 6)
        fit, = result["candidates"]
        self.assertEqual(fit["target_indices"], [2, 0, 1])
        self.assertAlmostEqual(fit["rotation_deg"], 37)
        for i in range(2):
            self.assertAlmostEqual(fit["pivot_xy_m"][i] + fit["pivot_delta_xy_m"][i],
                                   sum(p[i] for p in target) / 3)

    def test_symmetric_reflected_and_budget_limited(self):
        square = [(0, 0), (1, 0), (1, 1), (0, 1)]
        result = match_planar_landmarks(square, square, 1e-10)
        self.assertEqual(result["accepted_count"], 4)
        partial = match_planar_landmarks(square, square, 1e-10, permutation_budget=1)
        self.assertFalse(partial["search_complete"])
        self.assertEqual(partial["accepted_count"], 1)
        reflected = match_planar_landmarks([(0, 0), (2, 0), (0, 1)], [(0, 0), (-2, 0), (0, 1)], 1e-10)
        self.assertEqual(reflected["accepted_count"], 0)
        with self.assertRaises(WorldError):
            match_planar_landmarks(square, [(0, 0)]*4, .1)

    def test_bounded_reply_reports_truncation_separately_from_search(self):
        row = [(i, 0) for i in range(5)]
        result = match_planar_landmarks(row, row, 100)
        self.assertEqual((result["accepted_count"], len(result["candidates"])), (120, 64))
        self.assertTrue(result["search_complete"])
        self.assertFalse(result["candidates_complete"])

    def test_fitted_angle_survives_small_or_large_coordinate_units(self):
        for scale in (1e-200, 1e200):
            source = [(0, 0), (2*scale, 0), (0, scale)]
            rotated = [(-y, x) for x, y in source]
            fit, = match_planar_landmarks(source, rotated, scale * 1e-12)["candidates"]
            self.assertEqual(fit["rotation_deg"], 90)
