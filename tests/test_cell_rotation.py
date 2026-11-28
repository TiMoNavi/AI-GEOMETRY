"""Continuous angular coverage, thin obstacles and incomplete occupancy evidence."""

from math import sqrt
import unittest

from angrid.core.errors import WorldError
from angrid.core.rotation import IDENTITY, axis_angle_rotation
from angrid.geometry.motion.cell_rotation import RotationSweep, check_cell_rotation, rotation_cover, rotation_parameters
from angrid.geometry.spatial.cell_cover import CellCover


TREE = {"origin_m": [-.125]*3, "root_size_m": .25, "max_depth": 0}
SOLID = {"cells": [{"depth": 0, "morton": 0, "state": "solid"}], "frontier": []}


def sweep(first=(2, 0, 0), second=(sqrt(2), sqrt(2), 0), angles=(0, 90), pivot=(0, 0, 0),
          axis="z", fixed=SOLID, orientation=IDENTITY, **kwargs):
    return check_cell_rotation(TREE, SOLID, (orientation, first), TREE, fixed, (IDENTITY, second),
                               axis=axis, pivot_m=pivot, angle_range_deg=angles, **kwargs)


def in_intervals(angle, intervals):
    return any(lo <= angle <= hi for lo, hi in intervals)


class CellRotationTests(unittest.TestCase):
    def test_oriented_cover_retains_tilt_before_aabb_is_requested(self):
        cover = CellCover(TREE, SOLID, (axis_angle_rotation("z", 45), (0, 0, 0)))
        oriented = cover.oriented_box(cover.root)
        low, high = cover.geometry(cover.root)
        point = (.15, .15, 0)
        self.assertTrue(all(lo < v < hi for lo, hi, v in zip(low, high, point)))
        self.assertEqual(oriented.point_side(point)[0], "outside")

    def test_endpoints_clear_but_midpoint_hits(self):
        self.assertEqual(sweep(angles=(0, 0))["status"], "clear")
        self.assertEqual(sweep(angles=(90, 90))["status"], "clear")
        result = sweep(angular_tolerance_deg=.25, max_intervals=256, max_pairs=1024)
        self.assertEqual(result["status"], "blocked")
        self.assertTrue(in_intervals(45, result["overlap_intervals_deg"]))
        self.assertTrue(in_intervals(0, result["clear_intervals_deg"]))
        self.assertTrue(in_intervals(90, result["clear_intervals_deg"]))
        self.assertIn(45, [w["angle_deg"] for w in result["overlap_witnesses"]])
        # Independent geometry: a rotated square vs a stationary square using
        # both objects' four planar SAT axes, then verify all reported intervals.
        from math import cos, radians, sin
        for i in range(901):
            angle = i / 10
            c, s = cos(radians(angle)), sin(radians(angle))
            dx, dy = 2*c - sqrt(2), 2*s - sqrt(2)
            extent = .125 * (1 + abs(s) + abs(c))
            hit = max(abs(dx), abs(dy), abs(dx*c + dy*s), abs(-dx*s + dy*c)) < extent
            if in_intervals(angle, result["clear_intervals_deg"]):
                self.assertFalse(hit)
            if in_intervals(angle, result["overlap_intervals_deg"]):
                self.assertTrue(hit)
            self.assertTrue(any(in_intervals(angle, result[key]) for key in
                                ("clear_intervals_deg", "overlap_intervals_deg", "unresolved_intervals_deg")))

    def test_reverse_and_oblique_axes_with_displaced_pivot(self):
        pivot = [2**42, -2, 4]
        start = [pivot[0]+2, -2, 4]
        end = [pivot[0], -4, 4]
        negative = sweep(first=start, second=end, pivot=pivot, angles=(0, -90), axis=[0, 0, 5])
        self.assertEqual(negative["status"], "blocked")
        self.assertTrue(in_intervals(-90, negative["overlap_intervals_deg"]))
        self.assertEqual(sweep(first=start, second=end, pivot=pivot, angles=(0, 90))["status"], "clear")
        # Cycling x->y under a 120-degree turn about (1,1,1).
        oblique = sweep(first=start, second=[pivot[0], 0, 4], pivot=pivot, axis=[1, 1, 1],
                        angles=(120, 120), orientation=axis_angle_rotation("y", 15))
        self.assertEqual(oblique["status"], "blocked")

    def test_uncertainty_budget_and_lower_dimensional_contact(self):
        frontier = {"cells": [], "frontier": [{"depth": 0, "morton": 0}]}
        result = sweep(angles=(44.5, 45.5), fixed=frontier)
        self.assertEqual(result["status"], "unresolved")
        self.assertEqual(result["overlap_witnesses"], [])
        self.assertEqual(sweep(first=[0]*3, second=[.25, 0, 0], angles=(0, 0))["status"], "unresolved")
        result = sweep(second=[1.75, .875, 0], max_intervals=1, max_pairs=1)
        self.assertEqual(result["status"], "unresolved")
        self.assertEqual(result["unresolved_intervals_deg"], [[0, 90]])
        self.assertEqual((result["pair_tests"], result["interval_tests"]), (1, 1))
        away = sweep(second=(0, 0, 3), fixed=frontier, angles=(-180, 180), max_pairs=1)
        self.assertEqual(away["status"], "clear")
        self.assertEqual(away["clear_intervals_deg"], [[-180, 180]])
        concentric = sweep(second=(1, 0, 0), angles=(-180, 180), max_pairs=1)
        self.assertEqual((concentric["status"], concentric["radial_pruned_pairs"]), ("clear", 1))
        empty = sweep(fixed={"cells": [], "frontier": []})
        self.assertEqual((empty["status"], empty["pair_tests"]), ("clear", 0))

    def test_parameter_validation(self):
        for args in ({"axis": [0, 0, 0]}, {"pivot": [1, 2]}, {"angles": (0, 361)},
                     {"angles": (float("nan"), 2)}, {"max_pairs": True}, {"max_intervals": 0},
                     {"angular_tolerance_deg": 0}):
            with self.subTest(args=args), self.assertRaises(WorldError):
                sweep(**args)

    def test_focus_and_leaf_evidence_when_resolution_is_exhausted(self):
        options = rotation_parameters("z", [0, 0, 0], [0, 90], 45)
        a = rotation_cover(TREE, SOLID, (IDENTITY, [0, 0, 0]), options["pivot_m"])
        b = rotation_cover(TREE, {"cells": [], "frontier": [{"depth": 0, "morton": 0}]},
                           (IDENTITY, [0, 0, 0]), options["pivot_m"])
        rotation = RotationSweep(a, b, **options)
        start = rotation.advance(1, 1)
        self.assertEqual(start["pending_windows"], 2)
        focused = rotation.advance(1, 1, focus_angle_deg=72)
        self.assertEqual(focused["visited_intervals_preview_deg"], [[45, 90]])
        last = rotation.advance(1, 1)
        self.assertEqual(last["unresolved_intervals_deg"], [[0, 90]])
        self.assertEqual(last["pending_windows"], 0)
        self.assertEqual(last["pair_tests_total"], 3)
        self.assertEqual(last["resolution_limit_count"], 2)
        example = last["resolution_examples"][0]
        self.assertEqual(example["fixed"], {"depth": 0, "morton": 0, "width_m": .25, "state": "unread"})
        self.assertEqual(example["next_action"], "increase_max_nodes_for_unread_regions")
