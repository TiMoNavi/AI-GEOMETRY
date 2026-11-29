"""Continuous insertion, touching and sparse-cover controls for cell motion."""

from fractions import Fraction
import math
import unittest

from angrid.core.errors import WorldError
from angrid.core.rotation import IDENTITY, axis_angle_rotation
from angrid.geometry.assets.voxel_assets import _morton_path
from angrid.geometry.motion.cell_translation import check_cell_translation
from angrid.geometry.spatial.oriented_box import BoxFrame, closest_pair


UNIT = {"origin_m": [0, 0, 0], "root_size_m": 1, "max_depth": 0}
GRID = {"origin_m": [0, 0, 0], "root_size_m": 4, "max_depth": 2}
IDENTITY_POSE = IDENTITY, [0, 0, 0]


def walk(cells, frontier=()):
    return {"cells": [{"depth": d, "morton": k, "state": s} for d, k, s in cells],
            "frontier": [{"depth": d, "morton": k} for d, k in frontier]}


SOLID = walk([(0, 0, "solid")])


def sweep(delta, first=SOLID, second=SOLID, pose_a=IDENTITY_POSE, pose_b=IDENTITY_POSE,
          tree_a=UNIT, tree_b=UNIT, budget=4096):
    return check_cell_translation(tree_a, first, pose_a, tree_b, second, pose_b,
                                  delta_m=delta, max_pairs=budget)


def covered(bands, t):
    for band in bands:
        lo, hi = map(Fraction, band["exact_range_t"])
        if ((lo < t or lo == t and band["lower_inclusive"])
                and (hi > t or hi == t and band["upper_inclusive"])):
            return True
    return False


class CellTranslationTests(unittest.TestCase):
    def test_clear_endpoints_middle_penetration_and_nonbinary_event_times(self):
        result = sweep([6, 0, 0], pose_b=(IDENTITY, [2, 0, 0]))
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["end_status"], "clear")
        self.assertEqual(result["pair_tests"], 1)
        band, = result["definite_overlap_intervals"]
        self.assertEqual(band["exact_range_t"], ["1/6", "1/2"])
        self.assertFalse(band["lower_inclusive"] or band["upper_inclusive"])
        self.assertEqual(result["overlap_witness"]["t_exact"], "1/3")
        self.assertTrue(covered(result["definite_contact_intervals"], Fraction(1, 6)))
        self.assertFalse(covered(result["possible_contact_intervals"], 1))

    def test_end_seating_and_edge_or_corner_touch(self):
        for shift, expect_face in (([0, 0, 2], True), ([1, 0, 2], False), ([1, 1, 2], False)):
            result = sweep([0, 0, -1], pose_a=(IDENTITY, shift))
            self.assertEqual(result["status"], "clear")
            self.assertEqual(result["possible_overlap_intervals"], [])
            self.assertEqual(result["definite_contact_intervals"][0]["exact_range_t"], ["1", "1"])
            witness = result["end_face_contact_witness"]
            if expect_face:
                self.assertEqual(witness["area_exact_m2"], "1")
                self.assertEqual(witness["fixed_to_moving_normal"], [0, 0, 1])
            else:
                self.assertIsNone(witness)
        grazing = sweep([6, 0, 0], pose_b=(IDENTITY, [2, 1, 0]))
        self.assertEqual(grazing["status"], "clear")
        self.assertEqual(grazing["definite_contact_intervals"][0]["exact_range_t"], ["1/6", "1/2"])

    def test_open_endpoints_at_shared_contact_are_preserved(self):
        first = walk([(2, _morton_path([0, 0, 0], 2), "solid")])
        second = walk([(2, _morton_path([x, 0, 0], 2), "solid") for x in (1, 3)])
        result = sweep([4, 0, 0], first, second, tree_a=GRID, tree_b=GRID)
        self.assertEqual([b["exact_range_t"] for b in result["definite_overlap_intervals"]],
                         [["0", "1/2"], ["1/2", "1"]])
        self.assertFalse(covered(result["definite_overlap_intervals"], Fraction(1, 2)))
        self.assertEqual(len(result["definite_contact_intervals"]), 1)
        self.assertTrue(covered(result["definite_contact_intervals"], Fraction(1, 2)))

    def test_rotated_plate_seats_on_partial_face(self):
        for rotation_a, rotation_b in ((45, 0), (0, 45)):
            result = sweep([0, 0, -1], pose_a=(axis_angle_rotation("z", rotation_a), [0, 0, 2]),
                           pose_b=(axis_angle_rotation("z", rotation_b), [0, 0, 0]))
            self.assertEqual(result["status"], "clear")
            seat = result["end_face_contact_witness"]
            self.assertEqual(seat["fixed_to_moving_normal"], [0, 0, 1])
            self.assertAlmostEqual(seat["area_m2"], math.sqrt(2) - 1)
            self.assertTrue(all(p[2] == 1 for p in seat["polygon_world_m"]))

    def test_unknown_frontier_and_budget_never_prove_freedom_in_candidates(self):
        pending = walk([], [(0, 0)])
        unknown = sweep([6, 0, 0], pending, pose_b=(IDENTITY, [2, 0, 0]))
        self.assertEqual(unknown["status"], "unresolved")
        self.assertEqual(unknown["stop_reason"], "selection_budget_reached")
        self.assertFalse(unknown["definite_contact_intervals"])
        self.assertTrue(covered(unknown["possible_overlap_intervals"], Fraction(1, 3)))
        self.assertEqual(sweep([0, 1, 0], pending, pose_b=(IDENTITY, [2, 0, 0]))["status"], "clear")

        shells = walk([(2, 0, "solid"), (2, 63, "solid")])
        args = dict(first=shells, tree_a=GRID, pose_b=(IDENTITY, [4, 0, 0]))
        exact = sweep([6, 0, 0], **args)
        short = sweep([6, 0, 0], budget=1, **args)
        self.assertEqual(short["status"], "unresolved")
        self.assertEqual(short["pair_tests"], 1)
        self.assertEqual(short["stop_reason"], "pair_budget_reached")
        self.assertGreater(short["remaining_pairs"], 0)
        for i in range(61):
            t = Fraction(i, 60)
            if covered(exact["definite_overlap_intervals"], t):
                self.assertTrue(covered(short["possible_overlap_intervals"], t))

    def test_arbitrary_rotations_match_independent_static_convex_distance(self):
        rot_a = axis_angle_rotation([1, 2, 1], 25)
        rot_b = axis_angle_rotation([1, -1, 2], 48)
        delta = [4, 1, .25]
        shift = [2, .5, .125]
        actual = sweep(delta, pose_a=(rot_a, [0, 0, 0]), pose_b=(rot_b, shift))
        b = BoxFrame({"rotation_axes": rot_b, "translation_m": shift}).cube([0, 0, 0], 1)
        for i in range(21):
            t = Fraction(i, 20)
            offset = [Fraction(value) * t for value in delta]
            a = BoxFrame({"rotation_axes": rot_a, "translation_m": offset}).cube([0, 0, 0], 1)
            self.assertEqual(covered(actual["definite_contact_intervals"], t), closest_pair(a, b)[0] == 0)
            self.assertEqual(covered(actual["definite_overlap_intervals"], t), a.interiors_overlap(b))

    def test_rest_containment_negative_travel_empty_and_invalid_inputs(self):
        stationary = sweep([0, 0, 0], tree_b=GRID)
        self.assertEqual(stationary["definite_overlap_intervals"][0]["exact_range_t"], ["0", "1"])
        self.assertEqual(stationary["end_status"], "blocked")
        reverse = sweep([-2, 0, 0], pose_a=(IDENTITY, [2, 0, 0]))
        self.assertTrue(covered(reverse["definite_overlap_intervals"], 1))
        self.assertFalse(covered(reverse["definite_overlap_intervals"], Fraction(1, 2)))
        empty = sweep([1, 0, 0], walk([]))
        self.assertEqual(empty["status"], "clear")
        self.assertEqual(empty["pair_tests"], 0)
        for bad in ((True, 0, 0), (float("nan"), 0, 0), [1, 0]):
            with self.assertRaises(WorldError):
                sweep(bad)
        with self.assertRaises(WorldError):
            sweep([0, 0, 0], budget=True)
