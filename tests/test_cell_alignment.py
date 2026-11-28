from fractions import Fraction
from itertools import product
import unittest

from angrid.core.errors import WorldError
from angrid.core.rotation import axis_angle_rotation, rotation_matrix
from angrid.geometry.queries.cell_alignment import align_support_intervals, directional_world_support


class CellAlignmentTests(unittest.TestCase):
    def test_exact_center_and_both_face_translations(self):
        moving = {"min": [1, 1], "max": [2, 2]}
        fixed = {"min": [0, 0], "max": [6, 6]}
        for mode, delta in (("min", -1), ("center", 1.5), ("max", 4)):
            with self.subTest(mode=mode):
                self.assertEqual(align_support_intervals(moving, fixed, mode), [delta, delta])

    def test_uncertain_support_extremes_and_rounding(self):
        moving = {"min": [-0.8, -0.7], "max": [0.4, 0.6]}
        fixed = {"min": [0.1, 0.3], "max": [0.85, 0.95]}
        low, high = align_support_intervals(moving, fixed, "center")
        for fixed_end, moving_end, bound in ((0, 1, low), (1, 0, high)):
            exact = sum(Fraction(fixed[key][fixed_end]) - Fraction(moving[key][moving_end])
                        for key in ("min", "max")) / 2
            if fixed_end == 0:
                self.assertLessEqual(Fraction(bound), exact)
            else:
                self.assertGreaterEqual(Fraction(bound), exact)
            self.assertAlmostEqual(bound, float(exact))

    def test_invalid_support_and_improper_pose(self):
        fixed = {"min": [0, 0], "max": [1, 1]}
        for invalid in ({"min": [1, 0], "max": [2, 2]}, {"min": [2, 2], "max": [0, 1]},
                        {"min": [0, 0], "max": [None, 1]}, {"min": [0, 0], "max": [1, float("inf")]}):
            with self.subTest(invalid=invalid), self.assertRaises(WorldError):
                align_support_intervals(invalid, fixed, "center")
        with self.assertRaises(WorldError):
            directional_world_support({}, {}, ([-1, 2, 3], [0, 0, 0]), "x")

    def test_world_support_projects_each_cube_in_oblique_pose(self):
        tree = {"origin_m": [-3.375, -2, 10], "root_size_m": 4, "max_depth": 2}
        rotation = axis_angle_rotation("z", 45)
        pose = (rotation, [5, 1, -3])
        # Two unit cubes on the diagonal. The parent box contains two other
        # corners which must not count towards these selected cubes' support.
        walk = {"cells": [{"depth": 2, "morton": k, "state": "solid"} for k in (0, 27)],
                "frontier": []}
        support = directional_world_support(tree, walk, pose, "x")
        row = tuple(map(Fraction, rotation_matrix(rotation)[0]))
        def extrema(offsets):
            points = (tuple(Fraction(o) + i + j for o, i, j in
                            zip(tree["origin_m"], shift, corner))
                      for shift in offsets for corner in product((0, 1), repeat=3))
            projections = [sum(r * p for r, p in zip(row, point)) + 5 for point in points]
            return min(projections), max(projections)
        real_min, real_max = extrema([(0, 0, 0), (3, 3, 0)])
        for name, actual in (("min", real_min), ("max", real_max)):
            lo, hi = support[name]
            self.assertLessEqual(Fraction(lo), actual)
            self.assertGreaterEqual(Fraction(hi), actual)
            self.assertAlmostEqual(lo, float(actual))
            self.assertAlmostEqual(hi, float(actual))
        walk["frontier"] = [{"depth": 2, "morton": 18}]  # At local (0, 3, 0).
        with_frontier = directional_world_support(tree, walk, pose, "x")
        self.assertLess(with_frontier["min"][0], support["min"][0] - 2)
        self.assertEqual(with_frontier["min"][1], support["min"][1])
        self.assertIsNone(directional_world_support(tree, {"cells": [], "frontier": walk["frontier"]}, pose, "x"))
