"""Witness uncertainty and identifiability of local voxel datums."""

from itertools import product
from math import acos, degrees, dist, hypot
import unittest

from angrid.core.errors import WorldError
from angrid.geometry.assets.voxel_assets import _morton_path
from angrid.geometry.queries.cell_datum import fit_cell_datum
from angrid.geometry.queries.datum_constraints import measure_constraint
from angrid.geometry.queries.datum_frames import transform_datum


TREE = {"max_depth": 6, "root_size_m": 1, "origin_m": [120, -23, 5]}


def boundary(index):
    return {"depth": 6, "morton": _morton_path(index, 6), "state": "boundary"}


def walk(points, frontier=()):
    return {"cells": [boundary(p) for p in points], "frontier": list(frontier)}


def angle(first, second):
    cosine = sum(a*b for a, b in zip(first, second)) / (hypot(*first)*hypot(*second))
    return degrees(acos(min(1, abs(cosine))))


class CellDatumTests(unittest.TestCase):
    def test_sloped_plane_translated_and_compatible_with_datum_tools(self):
        points = [(x, y, 8 + x//4) for x, y in product(range(4, 61, 4), repeat=2)]
        result = fit_cell_datum(TREE, walk(points), kind="plane")
        datum = result["datum"]
        self.assertEqual(result["status"], "fitted")
        self.assertFalse(result["source_geometry_certified"])
        self.assertTrue(result["orientation_sign_ambiguous"])
        self.assertEqual(len(result["direction_witness_regions"]), 3)
        self.assertEqual(result["direction_witness_regions"], result["recheck_regions"][:3])
        self.assertEqual(result["recheck_candidates"][0]["reason"], "direction_error_witness")
        self.assertLess(result["direction_error_upper_deg"], 18)
        # All cells admit samples on this more steeply inclined plane.
        actual = [-.26, 0, 1]
        self.assertLessEqual(angle(actual, datum["normal"]), result["direction_error_upper_deg"])
        reference = {"kind": "plane", "point_m": datum["point_m"], "normal": actual}
        difference = measure_constraint(datum, reference, "parallel")
        self.assertLessEqual(difference["angle_residual_deg"], result["direction_error_upper_deg"])
        turned = transform_datum(datum, {"rotation_axes": [-2, 1, 3], "translation_m": [2, 3, 0]}, None)
        self.assertEqual(turned["point_m"][0], -datum["point_m"][1] + 2)
        self.assertLessEqual(result["residual_interval_m"][1], .011)
        self.assertLessEqual(result["position_error_upper_m"], .014)
        self.assertEqual(result["support_bounds_m"]["min"][0], 120 + 4/64)

    def test_skew_axis_contains_line_allowed_by_candidate_cells(self):
        cells = [(i, i//2, i//4) for i in range(0, 61, 4)]
        result = fit_cell_datum(TREE, walk(cells), kind="axis")
        self.assertEqual(result["status"], "fitted")
        delta = angle(result["datum"]["direction"], [1, .504, .244])
        self.assertLessEqual(delta, result["direction_error_upper_deg"])
        self.assertLess(result["direction_error_upper_deg"], 4)
        self.assertEqual(result["residual_interval_m"][0], 0)

    def test_single_leaf_centroid_and_roundoff_at_translated_origin(self):
        tree = dict(TREE, origin_m=[2**52, 0, 0])
        result = fit_cell_datum(tree, walk([(1, 2, 3)]), kind="point")
        self.assertEqual(result["status"], "fitted")
        self.assertIsNone(result["direction_error_upper_deg"])
        # Use a translated coordinate in exact local units for the reference:
        # the reported world point lost the small x component at serialization.
        local_center = [0., 2.5/64, 3.5/64]
        error = dist(local_center, [2/64, 3/64, 4/64])
        self.assertLessEqual(error, result["position_error_upper_m"])
        self.assertLessEqual(error, result["residual_interval_m"][1])
        self.assertEqual(result["datum"]["point_m"][0], 2**52)
        one = walk([(1, 2, 3)])
        self.assertIsNone(fit_cell_datum(tree, one, kind="plane")["datum"])

    def test_unknown_and_frontier_are_not_witnesses(self):
        points = [(2, 2, 9), (55, 2, 9), (2, 55, 9), (55, 55, 9)]
        selected = walk(points, [{"depth": 4, "morton": 0}])
        # A clipped child cannot inherit the boundary witness of its parent.
        selected["cells"].append({**boundary((15, 15, 15)), "evidence_depth": 3, "evidence_morton": 7})
        selected["cells"].append({**boundary((6, 6, 6)), "state": "solid"})
        result = fit_cell_datum(TREE, selected, kind="plane")
        self.assertEqual(result["status"], "unresolved")
        self.assertIsNone(result["datum"])
        self.assertEqual(result["candidate_datum"]["kind"], "plane")
        self.assertEqual(result["boundary_cell_count"], 4)
        self.assertEqual(result["pending_cell_count"], 2)
        self.assertEqual(result["recheck_regions"][0], selected["frontier"][0])
        none = fit_cell_datum(TREE, walk([], selected["frontier"]), kind="point")
        self.assertEqual(none["stop_reason"], "no_observed_boundary")
        self.assertIsNone(none["residual_interval_m"])

    def test_isotropic_thick_and_collinear_supports(self):
        isotropic = walk(product((2, 40), repeat=3))
        for kind in ("axis", "plane"):
            self.assertIsNone(fit_cell_datum(TREE, isotropic, kind=kind)["datum"])
        self.assertIsNone(fit_cell_datum(TREE, walk([(i,i,i) for i in range(50)]), kind="plane")["datum"])
        thick = fit_cell_datum(TREE, walk(product((3, 50), (3, 50), (5, 12))), kind="plane")
        self.assertEqual(thick["stop_reason"], "fitted_datum_misses_boundary_cells")
        self.assertGreater(thick["residual_interval_m"][0], 0)
        self.assertIsNone(thick["datum"])
        with self.assertRaises(WorldError):
            fit_cell_datum(TREE, isotropic, kind="sphere")
