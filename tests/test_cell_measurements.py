from fractions import Fraction
import math
import unittest

from angrid.core.errors import WorldError
from angrid.geometry.queries.cell_measurements import measure_selection


TREE = {"origin_m": [-10, 5, 0], "root_size_m": 4, "max_depth": 2}


def leaf(depth, morton, state):
    return {"depth": depth, "morton": morton, "state": state}


def walk(*cells, frontier=()):
    return {"cells": cells, "frontier": frontier}


class CellMeasurementsTests(unittest.TestCase):
    def test_volume_trace_records_each_actual_contribution_and_unread_bound(self):
        cells = walk(leaf(1, 1, "solid"), leaf(2, 0, "empty"), leaf(2, 3, "boundary"),
                     frontier=[{"depth": 2, "morton": 6}])
        events = []
        result = measure_selection(TREE, cells, events=events)
        self.assertEqual(result, measure_selection(TREE, cells))
        self.assertEqual([e["morton"] for e in events], [1, 0, 3, 6])
        self.assertEqual([e["reason"] for e in events], ["inner_and_outer", "empty_zero", "outer_only", "unread_outer_only"])
        self.assertEqual([e["volume_delta_m3"] for e in events], [[8, 8], [0, 0], [0, 1], [0, 1]])
        self.assertEqual([e["volume_total_m3"] for e in events], [[8, 8], [8, 8], [8, 9], [8, 10]])
        self.assertEqual(events[-1]["volume_total_m3"], result["volume_interval_m3"])

    def test_mixed_depth_projection_union_and_supports(self):
        # The top pair projects onto a fine tile inside the coarse bottom tile.
        # The separate boundary tile extends only the possible footprint.
        cells = walk(leaf(1, 0, "solid"), leaf(2, 32, "solid"), leaf(2, 36, "solid"),
                     leaf(2, 8, "boundary"))
        result = measure_selection(TREE, cells, slice_m=2)
        self.assertEqual(result["volume_interval_m3"], [10, 11])
        self.assertEqual(result["projection"]["area_interval_m2"], [4, 5])
        self.assertEqual(result["section"]["area_interval_m2"], [1, 1])
        self.assertEqual(result["projection"]["uv_axes"], ["x", "y"])
        self.assertEqual(result["projection"]["bounds_center_uv_interval_m"], [[-9, -8.5], [6, 6]])
        self.assertEqual(result["support_intervals_m"]["x"], {"min": [-10, -10], "max": [-8, -7]})
        self.assertEqual(result["support_intervals_m"]["z"], {"min": [0, 0], "max": [4, 4]})

    def test_frontier_bounds_contain_later_measurement(self):
        unfinished = walk(leaf(1, 0, "solid"), frontier=[{"depth": 1, "morton": 3}])
        complete = walk(leaf(1, 0, "solid"), leaf(2, 25, "solid"), leaf(2, 30, "unknown"))
        before = measure_selection(TREE, unfinished, slice_m=0)
        after = measure_selection(TREE, complete, slice_m=0)
        self.assertEqual(before["volume_interval_m3"], [8, 16])
        self.assertEqual(after["volume_interval_m3"], [9, 10])
        self.assertEqual(before["projection"]["area_interval_m2"], [4, 8])
        self.assertEqual(after["projection"]["area_interval_m2"], [5, 6])
        self.assertEqual(before["section"]["area_interval_m2"], [4, 8])
        self.assertEqual(after["section"]["area_interval_m2"], [5, 5])

    def test_sections_use_single_layer_at_shared_face_and_include_root_top(self):
        cubes = walk(leaf(1, 0, "solid"), leaf(1, 4, "unknown"))
        for height, expected in ((-1, [0, 0]), (0, [4, 4]), (2, [0, 4]),
                                 (4, [0, 4]), (4.01, [0, 0])):
            with self.subTest(height=height):
                observed = measure_selection(TREE, cubes, slice_m=height)["section"]
                self.assertEqual(observed["area_interval_m2"], expected)

    def test_axis_permutations_for_asymmetric_footprint(self):
        # Bottom octants 0,1,2 form an L. Its rectangle center differs from its centroid.
        cells = walk(*(leaf(1, key, "solid") for key in (0, 1, 2)))
        for axis, axes, area, center in (
                ("x", ["y", "z"], 8, [7, 1]), ("y", ["x", "z"], 8, [-8, 1]),
                ("z", ["x", "y"], 12, [-8, 7])):
            with self.subTest(axis=axis):
                result = measure_selection(TREE, cells, axis=axis)
                projection = result["projection"]
                self.assertEqual(projection["uv_axes"], axes)
                self.assertEqual(projection["area_interval_m2"], [area, area])
                self.assertEqual(projection["bounds_center_uv_interval_m"], [[v, v] for v in center])
                self.assertIsNone(result["section"])

    def test_no_witness_yields_no_support_or_center_even_when_budget_limited(self):
        for pending, expected in ((walk(), 0), (walk(leaf(1, 0, "boundary")), 4),
                                  (walk(leaf(1, 0, "mixed")), 4),
                                  (walk(frontier=[{"depth": 0, "morton": 0}]), 16)):
            with self.subTest(pending=pending):
                result = measure_selection(TREE, pending)
                self.assertIsNone(result["support_intervals_m"])
                self.assertIsNone(result["projection"]["bounds_center_uv_interval_m"])
                self.assertEqual(result["projection"]["area_interval_m2"], [0, expected])

    def test_fractional_and_deeply_compressed_cell(self):
        tree = {"origin_m": [0.1, -0.1, 4.3], "root_size_m": 0.1, "max_depth": 17}
        observed = measure_selection(tree, walk(leaf(0, 0, "solid")))
        unit = Fraction(0.1)
        for bounds, value in ((observed["volume_interval_m3"], unit ** 3),
                              (observed["projection"]["area_interval_m2"], unit ** 2),
                              (observed["support_intervals_m"]["z"]["max"], Fraction(4.3) + unit)):
            self.assertLessEqual(bounds[0], value)
            self.assertLessEqual(value, bounds[1])
            self.assertLessEqual(bounds[1] - bounds[0], math.ulp(float(value)))

    def test_invalid_arguments(self):
        for options in ({"axis": ""}, {"axis": "xy"}, {"slice_m": math.nan}, {"slice_m": True}):
            with self.subTest(options=options), self.assertRaises(WorldError):
                measure_selection(TREE, walk(), **options)
