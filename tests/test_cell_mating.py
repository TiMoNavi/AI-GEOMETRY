import itertools
import math
import unittest

from angrid.core.errors import WorldError
from angrid.core.rotation import IDENTITY, axis_angle_rotation, rotate_vector
from angrid.geometry.queries.cell_mating import match_cell_features


TREE = {"origin_m": [-.5] * 3, "root_size_m": 2, "max_depth": 1}
REGION = {"depth": 1, "morton": 0}


def feature(center, occupancy="solid", *, orientation=IDENTITY, frontier=()):
    walk = {"regions": [REGION, *frontier], "cells": [{**REGION, "state": occupancy}],
            "frontier": list(frontier)}
    return TREE, walk, (orientation, center), occupancy


class CellMatingTests(unittest.TestCase):
    def test_one_transform_for_shuffled_pins_and_bounded_sockets_on_every_axis(self):
        for axis in "xyz":
            i = "xyz".index(axis)
            u, v = (i + 1) % 3, (i + 2) % 3
            points = []
            for x, y in [(10, -2), (12, -2), (10, 1)]:
                p = [0, 0, 0]
                p[u], p[v] = x, y
                points.append(p)
            moved = [list(rotate_vector(axis_angle_rotation(axis, 90), p)) for p in points]
            for p in moved:
                p[u] += 6
                p[v] -= 3
                p[i] += 4  # Axial seating is checked separately.
            result = match_cell_features([feature(p) for p in points],
                                         [feature(moved[j], "empty") for j in (2, 0, 1)],
                                         axis=axis, tolerance_m=0)
            self.assertEqual(result["status"], "matched")
            fit, = result["candidates"]
            self.assertEqual(fit["target_indices"], [1, 2, 0])
            self.assertEqual(fit["rotation_deg"], 90)
            self.assertEqual([fit["translation_m"][i], fit["translation_m"][u], fit["translation_m"][v]], [0, 6, -3])
            self.assertEqual(fit["residual_intervals_m"], [[0, 0]] * 3)
            self.assertEqual(result["excluded_correspondences"], 5)

    def test_general_rotation_and_symmetric_alternatives(self):
        points = [(0, 0, 0), (3, 0, 0), (0, 2, 0)]
        turned = [rotate_vector(axis_angle_rotation("z", 37), p) for p in points]
        fit, = match_cell_features([feature(p) for p in points],
                                   [feature(p, "empty") for p in turned], tolerance_m=1e-8)["candidates"]
        self.assertAlmostEqual(fit["rotation_deg"], 37)
        self.assertEqual(fit["status"], "within_tolerance")
        square = [feature([x, y, 0]) for x, y in itertools.product((0, 1), repeat=2)]
        result = match_cell_features(square, square, tolerance_m=1e-12)
        self.assertEqual(result["within_tolerance_count"], 4)
        self.assertEqual(len(result["candidates"]), 4)
        self.assertTrue(result["candidates_complete"])
        mirrored = [feature((-x, y, z)) for x, y, z in points]
        self.assertEqual(match_cell_features([feature(p) for p in points], mirrored)["status"], "excluded")

    def test_impossible_pattern_and_ambiguous_frontier(self):
        a = [feature((0, 0, 0)), feature((2, 0, 0))]
        b = [feature((0, 0, 0), "empty"), feature((3, 0, 0), "empty")]
        result = match_cell_features(a, b, tolerance_m=.49)
        self.assertEqual(result["status"], "excluded")
        self.assertEqual(result["excluded_correspondences"], 2)
        self.assertEqual(match_cell_features(a, b, tolerance_m=.5)["within_tolerance_count"], 2)
        # Unread positive-x neighbour makes the void's center uncertain by half a cell.
        b = [feature((0, 0, 0), "empty", frontier=[{"depth": 1, "morton": 1}]),
             feature((2, 0, 0), "empty")]
        result = match_cell_features(a, b, tolerance_m=.01)
        self.assertEqual(result["fixed_center_intervals_uv_m"][0], [[0, .5], [0, 0]])
        self.assertEqual(result["status"], "unresolved")
        self.assertEqual(result["within_tolerance_count"], 0)

    def test_local_datum_transforms_with_an_asymmetric_feature(self):
        cells = [{"depth": 1, "morton": m, "state": "solid"} for m in (0, 1, 2)]
        walk = {"cells": cells, "frontier": [], "regions": [REGION]}
        tilted = axis_angle_rotation("z", 45)
        irregular = (TREE, walk, (tilted, [3, 7, 0]), "solid")
        center = rotate_vector(tilted, (.5, .5, 0.))
        features = [irregular, feature((9, 11, 0))]
        result = match_cell_features(features, features)
        for interval, expected in zip(result["moving_center_intervals_uv_m"][0], [3 + center[0], 7 + center[1]]):
            self.assertLessEqual(interval[0], expected)
            self.assertGreaterEqual(interval[1], expected)
        self.assertEqual(result["status"], "matched")

    def test_missing_void_evidence_indistinguishable_points_and_limits(self):
        a = [feature((0, 0, 0)), feature((1, 0, 0))]
        tree, walk, pose, occupancy = feature((0, 0, 0), "empty")
        no_witness = {**walk, "cells": [], "frontier": [REGION]}
        self.assertEqual(match_cell_features(a, [(tree, no_witness, pose, occupancy), a[1]])["stop_reason"],
                         "feature_has_no_confirmed_occupancy")
        with self.assertRaises(WorldError):
            match_cell_features(a, [(tree, {**walk, "regions": [{"depth": 0, "morton": 0}]}, pose, occupancy), a[1]])
        self.assertEqual(match_cell_features(a, [a[0]] * 2)["status"], "unresolved")
        for args in ({"axis": "w"}, {"tolerance_m": math.nan}):
            with self.assertRaises(WorldError):
                match_cell_features(a, a, **args)
