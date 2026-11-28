"""Disjoint material covers, exact contact dimensions and incomplete pair searches."""

from itertools import product
import math
from random import Random
import unittest

from angrid.core.errors import WorldError
from angrid.core.rotation import IDENTITY, axis_angle_rotation
from angrid.geometry.assets.voxel_assets import _decode_morton
from angrid.geometry.queries.cell_material_relation import compare_cell_material


UNIT = {"origin_m": [0, 0, 0], "root_size_m": 1, "max_depth": 0}
POSE = (IDENTITY, [0, 0, 0])


def walk(states, frontier=()):
    return {"cells": [{"depth": d, "morton": k, "state": state} for d, k, state in states],
            "frontier": [{"depth": d, "morton": k} for d, k in frontier]}


SOLID = walk([(0, 0, "solid")])


def compare(a=SOLID, b=SOLID, *, tree_a=UNIT, tree_b=UNIT, pose_a=POSE, pose_b=POSE, budget=4096):
    return compare_cell_material(tree_a, a, pose_a, tree_b, b, pose_b, max_pairs=budget)


class CellMaterialRelationTests(unittest.TestCase):
    def test_point_edge_face_volume_and_single_face_area(self):
        cases = [([1.001, 0, 0], -1, "separated", 0), ([1, 1, 1], 0, "point_contact", 0),
                 ([1, 1, .25], 1, "edge_contact", 0), ([1, .25, 0], 2, "face_contact", 0),
                 ([.875, .25, 0], 3, "positive_volume_overlap", .125 * .75)]
        for shift, dim, status, overlap in cases:
            with self.subTest(shift=shift):
                report = compare(pose_b=(IDENTITY, shift))
                self.assertEqual(report["status"], status)
                self.assertEqual(report["intersection_dimension_interval"], [dim, dim])
                self.assertEqual(report["overlap_volume_interval_m3"], [overlap] * 2)
                self.assertEqual(report["a_minus_b_volume_interval_m3"], [1-overlap] * 2)
                self.assertEqual(report["b_minus_a_volume_interval_m3"], [1-overlap] * 2)
                if dim == 2:
                    self.assertEqual(report["contact_witness"]["face_area_interval_m2"], [.75] * 2)

    def test_unequal_lattices_and_containment(self):
        big = {"origin_m": [-1, -2, -3], "root_size_m": 4, "max_depth": 2}
        pose = (axis_angle_rotation("z", 90), [0, 0, -.5])
        r = compare(tree_a=big, pose_b=pose)
        self.assertEqual(r["overlap_volume_interval_m3"], [1, 1])
        self.assertEqual(r["a_minus_b_volume_interval_m3"], [63, 63])
        self.assertEqual(r["b_minus_a_volume_interval_m3"], [0, 0])

    def test_material_difference_uses_both_cross_cover_volumes(self):
        tree = {**UNIT, "root_size_m": 2, "max_depth": 1}
        a = walk([(1, 0, "solid"), (1, 7, "unknown")])
        b = walk([(1, 0, "boundary"), (1, 7, "solid"), (1, 1, "solid")])
        r = compare(a, b, tree_a=tree, tree_b=tree)
        self.assertEqual(r["overlap_volume_interval_m3"], [0, 2])
        self.assertEqual(r["a_minus_b_volume_interval_m3"], [0, 1])
        self.assertEqual(r["b_minus_a_volume_interval_m3"], [1, 2])
        self.assertEqual(r["intersection_dimension_interval"], [2, 3])
        self.assertEqual(r["status"], "unresolved")
        self.assertTrue(r["recheck_pairs"])

    def test_rotated_square_prisms_exact_intersection_and_coplanar_face(self):
        tree = {"origin_m": [-1, -1, 0], "root_size_m": 2, "max_depth": 0}
        angle = axis_angle_rotation("z", 45)
        overlap_area = 8 * (math.sqrt(2) - 1)
        r = compare(tree_a=tree, tree_b=tree, pose_b=(angle, [0, 0, 1]))
        self.assertEqual(r["status"], "positive_volume_overlap")
        for bound in r["overlap_volume_interval_m3"]:
            self.assertAlmostEqual(bound, overlap_area)
        face = compare(tree_a=tree, tree_b=tree, pose_b=(angle, [0, 0, 2]))
        self.assertEqual(face["status"], "face_contact")
        for bound in face["contact_witness"]["face_area_interval_m2"]:
            self.assertAlmostEqual(bound, overlap_area)
        # Collinear overlap of two rotated faces along their shared top rim.
        edge = compare(pose_b=(angle, [1, 1, 0]))
        self.assertEqual(edge["status"], "edge_contact")
        point = compare(pose_b=(angle, [1, 1, 1]))
        self.assertEqual(point["status"], "point_contact")

    def test_unread_nodes_cannot_supply_a_contact_witness(self):
        unknown = walk([], [(0, 0)])
        r = compare(b=unknown, pose_b=(IDENTITY, [1, 0, 0]))
        self.assertEqual(r["intersection_dimension_interval"], [-1, 2])
        self.assertIsNone(r["contact_witness"])
        self.assertEqual(r["a_minus_b_volume_interval_m3"], [1, 1])
        self.assertEqual(r["recheck_pairs"][0]["b"], {"depth": 0, "morton": 0})
        self.assertEqual(r["recheck_pairs"][0]["side_actions"], {"b": "read_stored_subtree"})
        boundary = compare(b=walk([(0, 0, "boundary")]))
        self.assertEqual(boundary["recheck_pairs"][0]["side_actions"], {"b": "resolve_leaf_evidence"})
        self.assertEqual(compare(b=walk([]))["status"], "separated")
        with self.assertRaises(WorldError):
            compare(budget=True)

    def test_unexamined_solid_pairs_need_more_comparisons(self):
        tree = {**UNIT, "max_depth": 1}
        selected = walk([(1, 0, "solid"), (1, 3, "solid")])
        limited = compare(selected, selected, tree_a=tree, tree_b=tree, budget=1)
        self.assertEqual(limited["pair_retry_action"], "increase_max_pairs")
        self.assertGreater(limited["unexamined_pair_count"], 0)
        for suggestion in limited["recheck_pairs"]:
            self.assertEqual(suggestion["next_action"], "increase_max_pairs")
            self.assertEqual(suggestion["recheck_sides"], [])
        complete = compare(selected, selected, tree_a=tree, tree_b=tree)
        self.assertIsNone(complete["pair_retry_action"])
        self.assertEqual(complete["status"], "positive_volume_overlap")

    def test_budgeted_intervals_contain_discrete_truth_and_narrow_monotonically(self):
        tree = {**UNIT, "root_size_m": 4, "max_depth": 2}
        rng = Random(437)
        for _ in range(12):
            sets = [rng.sample(range(64), 7) for _ in range(2)]
            inner = [set(items[::2]) for items in sets]
            outer = [set(items) for items in sets]
            wa, wb = (walk([(2, k, "solid" if k in i else "boundary") for k in o])
                      for i, o in zip(inner, outer))
            expected = {"overlap_volume_interval_m3": [len(inner[0] & inner[1]), len(outer[0] & outer[1])],
                        "a_minus_b_volume_interval_m3": [len(inner[0] - outer[1]), len(outer[0] - inner[1])],
                        "b_minus_a_volume_interval_m3": [len(inner[1] - outer[0]), len(outer[1] - inner[0])]}
            dimensions = []
            for group in (inner, outer):
                maximum = -1
                for a, b in product(*group):
                    gaps = [abs(x-y) for x, y in zip(_decode_morton(a, 2), _decode_morton(b, 2))]
                    if max(gaps) <= 1:
                        maximum = max(maximum, gaps.count(0))
                dimensions.append(maximum)
            expected["intersection_dimension_interval"] = dimensions
            last = None
            for budget in (1, 8, 42, 4096):
                r = compare(wa, wb, tree_a=tree, tree_b=tree, budget=budget)
                self.assertLessEqual(r["pair_tests"], budget)
                for key, (low, high) in expected.items():
                    self.assertLessEqual(r[key][0], low)
                    self.assertGreaterEqual(r[key][1], high)
                    if last:
                        self.assertGreaterEqual(r[key][0], last[key][0])
                        self.assertLessEqual(r[key][1], last[key][1])
                last = r
            for key, bounds in expected.items():
                self.assertEqual(last[key], bounds)
