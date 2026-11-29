from fractions import Fraction
from itertools import product
import math
from random import Random
import unittest

from angrid.core.errors import WorldError
from angrid.core.rotation import IDENTITY, axis_angle_rotation, rotation_matrix
from angrid.geometry.assets.voxel_assets import _morton_path
from angrid.geometry.queries.cell_footprint_relation import compare_cell_footprints


TREE = {"origin_m": [0, 0, 0], "root_size_m": 4, "max_depth": 2}
POSE = (IDENTITY, [0, 0, 0])


def cell(x, y, z=0, state="solid"):
    return {"depth": 2, "morton": _morton_path((x, y, z), 2), "state": state}


def walk(*cells, frontier=()):
    return {"cells": cells, "frontier": frontier}


def compare(a, b, pose_a=POSE, pose_b=POSE, tree_a=TREE, tree_b=TREE, axis="z"):
    return compare_cell_footprints(tree_a, a, pose_a, tree_b, b, pose_b, axis=axis)


class CellFootprintRelationTests(unittest.TestCase):
    def test_hole_overhang_and_height_overlaps(self):
        floor = walk(*(cell(x, y) for x, y in product(range(4), repeat=2) if x != 1 or y != 1))
        # A top tile over the hole belongs to the footprint even with no foot below.
        subject = walk(cell(0, 1), cell(0, 1, 2), cell(1, 1, 3))
        result = compare(subject, floor)
        self.assertEqual(result["intersection_area_interval_m2"], [1, 1])
        self.assertEqual(result["outside_area_interval_m2"], [1, 1])
        self.assertEqual(result["status"], "outside")
        self.assertEqual(result["outside_witness_uv_m"], [1.5, 1.5])
        self.assertEqual(result["projected_rectangle_counts"]["subject_outer"], 2)
        contained = compare(walk(cell(0, 1), cell(0, 0)), floor)
        self.assertEqual(contained["status"], "contained")
        self.assertIsNone(contained["outside_witness_uv_m"])

    def test_unread_is_outer_only_and_empty_is_subset(self):
        a = walk(cell(0, 0), frontier=[cell(1, 0, state="unknown")])
        container = walk(cell(0, 0), cell(1, 0, state="unknown"))
        unresolved = compare(a, container)
        self.assertEqual(unresolved["intersection_area_interval_m2"], [1, 2])
        self.assertEqual(unresolved["outside_area_interval_m2"], [0, 1])
        self.assertEqual(unresolved["status"], "unresolved")
        self.assertEqual(compare(walk(), a)["status"], "contained")
        self.assertEqual(compare(a, walk())["status"], "outside")
        self.assertEqual(compare(a, walk(cell(0, 0), cell(1, 0)))["status"], "contained")

    def test_mixed_scales_root_sizes_independent_translations_and_rotations(self):
        # Maps local Y to world X, after a quarter turn and a non-grid translation.
        a = walk({"depth": 1, "morton": 0, "state": "solid"})
        b = walk({"depth": 0, "morton": 0, "state": "solid"})
        small = {"origin_m": [0, 0, 0], "root_size_m": 1, "max_depth": 17}
        turn = ((-2, 1, 3), [2.25, 0, 5])
        fixed = (IDENTITY, [0, .5, 0])
        observed = compare(a, b, turn, fixed, tree_b=small)
        self.assertEqual(observed["intersection_area_interval_m2"], [.75, .75])
        self.assertEqual(observed["outside_area_interval_m2"], [3.25, 3.25])
        self.assertEqual(compare(a, b, (rotation_matrix(turn[0]), turn[1]), fixed, tree_b=small), observed)
        for axis, axes in (("x", ["y", "z"]), ("y", ["x", "z"])):
            observed = compare(a, b, turn, fixed, tree_b=small, axis=axis)
            self.assertEqual(observed["uv_axes"], axes)
            self.assertEqual(observed["outside_area_interval_m2"], [4, 4])

    def test_sub_ulp_offsets_and_nonrepresentable_outside_witness(self):
        # No binary float lies strictly inside the X extent of this selected box.
        a = walk(cell(0, 0))
        shift = (IDENTITY, [2**53, 0, 0])
        result = compare(a, walk(), shift)
        self.assertEqual(result["status"], "outside")
        self.assertIsNone(result["outside_witness_uv_m"])
        self.assertEqual(Fraction(result["outside_witness_uv_exact_m"][0]), 2**53 + Fraction(1, 2))
        width = .1
        tiny = {"origin_m": [0, 0, 0], "root_size_m": width, "max_depth": 0}
        tile = walk({"depth": 0, "morton": 0, "state": "solid"})
        interval = compare(tile, walk(), tree_a=tiny)["outside_area_interval_m2"]
        truth = Fraction(width) ** 2
        self.assertLessEqual(interval[0], truth)
        self.assertGreaterEqual(interval[1], truth)
        self.assertLessEqual(interval[1] - interval[0], math.ulp(float(truth)))

    def test_random_sparse_boxes_against_independent_grid_enumeration(self):
        rng = Random(24)
        for _ in range(80):
            covers, walks, poses = [], [], []
            for _ in range(2):
                inner, outer, leaves = set(), set(), []
                shift = rng.randrange(-3, 3), rng.randrange(-3, 3)
                poses.append((IDENTITY, [shift[0], shift[1], 0]))
                for x, y, z in product(range(4), repeat=3):
                    state = rng.choice(("solid", "unknown", "empty", "empty"))
                    if state != "empty":
                        leaves.append(cell(x, y, z, state))
                        pixel = (x + shift[0], y + shift[1])
                        outer.add(pixel)
                        if state == "solid":
                            inner.add(pixel)
                covers.append((inner, outer))
                walks.append(walk(*leaves))
            observed = compare(*walks, *poses)
            (ai, ao), (bi, bo) = covers
            self.assertEqual(observed["intersection_area_interval_m2"], [len(ai & bi), len(ao & bo)])
            self.assertEqual(observed["outside_area_interval_m2"], [len(ai - bo), len(ao - bi)])
            if ai - bo:
                point = tuple(map(math.floor, observed["outside_witness_uv_m"]))
                self.assertIn(point, ai - bo)

    def test_reject_oblique_plane_frame(self):
        with self.assertRaisesRegex(WorldError, "aligned"):
            compare(walk(), walk(), (axis_angle_rotation("z", 30), [0, 0, 0]))

    def test_lattice_descent_at_large_requested_depth_stays_sparse(self):
        tree = {"origin_m": [0, 0, 0], "root_size_m": 1, "max_depth": 17}
        big = walk({"depth": 0, "morton": 0, "state": "solid"})
        small = walk({"depth": 17, "morton": 0, "state": "solid"})
        result = compare(big, small, tree_a=tree, tree_b=tree)
        self.assertEqual(result["outside_area_interval_m2"], [1 - 2**-34] * 2)
        self.assertEqual(result["intersection_area_interval_m2"], [2**-34] * 2)
        self.assertEqual(set(result["projected_rectangle_counts"].values()), {1})

