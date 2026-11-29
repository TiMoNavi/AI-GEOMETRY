from itertools import product
import math
from random import Random
import unittest

from shapely.geometry import LineString, Point, box
from shapely.ops import unary_union

from angrid.core.errors import WorldError
from angrid.core.rotation import IDENTITY, axis_angle_rotation
from angrid.geometry.assets.voxel_assets import _morton_path
from angrid.geometry.queries.cell_footprint_distance import measure_footprint_boundary_distance


TREE = {"origin_m": [0, 0, 0], "root_size_m": 4, "max_depth": 2}
POSE = (IDENTITY, [0, 0, 0])


def cell(x, y, z=0, *, depth=2, state="solid"):
    return {"depth": depth, "morton": _morton_path((x, y, z), depth), "state": state}


def measure(cells, segment, threshold=None, *, frontier=(), axis="z", pose=POSE, tree=TREE):
    walk = {"cells": cells, "frontier": frontier}
    return measure_footprint_boundary_distance(tree, walk, pose, axis=axis,
                                               segment_uv_m=segment, threshold_m=threshold)


class CellFootprintDistanceTests(unittest.TestCase):
    def test_mixed_depths_and_projected_duplicates_leave_no_inner_edges(self):
        cells = [cell(0, 0, depth=1), cell(0, 0, 3), cell(2, 0), cell(2, 1), cell(2, 0, 3)]
        result = measure(cells, [(1, 1), (2, 1)], 1)
        self.assertEqual(result["distance_interval_m"], [1, 1])
        self.assertEqual(result["threshold_status"], "pass")
        self.assertEqual(measure(cells, [(1, 1), (2, 1)], math.nextafter(1, 2))["threshold_status"], "fail")
        self.assertEqual(measure(cells, [(2.5, 1), (3.5, 1)])["distance_interval_m"], [0, 0])

    def test_holes_and_finite_segments(self):
        ring = [cell(x, y) for x, y in product(range(4), repeat=2) if (x, y) != (1, 1)]
        for gate, expected in [([(1.25, 1.5), (1.75, 1.5)], .25),
                               ([(.5, 1.5), (1.25, 1.5)], 0),
                               ([(4.5, 1.5), (6, 1.5)], .5),
                               ([(4, 4), (5, 3)], 0),
                               ([(7, 8), (9, 9)], 5)]:
            self.assertEqual(measure(ring, gate)["distance_interval_m"], [expected] * 2)

    def test_frontier_and_boundary_states_bound_both_sides_of_silhouette(self):
        cells = [cell(0, 0), cell(2, 0, state="boundary")]
        frontier = [{"depth": 2, "morton": _morton_path((1, 0, 0), 2)}]
        segment = [(1.75, .5), (1.875, .5)]
        result = measure(cells, segment, .5, frontier=frontier)
        self.assertEqual(result["distance_interval_m"], [0, .75])
        self.assertEqual(result["threshold_status"], "unresolved")
        self.assertEqual(result["stop_reason"], "selection_budget_reached")
        inside = measure(cells, [(.75, .5), (.75, .5)], frontier=frontier)
        self.assertEqual(inside["distance_interval_m"], [.25, .5])
        unknown = measure([], [(2, .5), (2, .5)], 1, frontier=frontier)
        self.assertEqual(unknown["distance_interval_m"], [0, None])
        self.assertEqual(unknown["threshold_status"], "unresolved")
        far = measure([], [(9, .5), (10, .5)], 1, frontier=frontier)
        self.assertEqual(far["distance_interval_m"], [7, None])
        self.assertEqual(far["threshold_status"], "unresolved")
        self.assertEqual(far["stop_reason"], "no_solid_witness")
        empty = measure([], segment, 0)
        self.assertIsNone(empty["distance_interval_m"])
        self.assertEqual(empty["threshold_status"], "unresolved")

    def test_reflected_coordinates_translation_and_projection_axis(self):
        cells = [cell(0, 0, depth=1), cell(0, 0, 3), cell(2, 0), cell(2, 1)]
        turned = ((-2, 1, 3), [2.25, -1, 8])
        xy = measure(cells, [(1.25, 0), (1.25, 1)], pose=turned)
        self.assertEqual(xy["distance_interval_m"], [1, 1])
        yz = measure([cell(0, 0)], [(-.75, 8.5), (-.25, 8.5)], axis="x", pose=turned)
        self.assertEqual(yz["distance_interval_m"], [.25, .25])
        self.assertEqual(yz["uv_axes"], ["y", "z"])

    def test_exact_threshold_below_float_resolution(self):
        # World coordinates reach 2**53 and a translated cube extends half a metre past it.
        tree = {"origin_m": [-.5, 0, 0], "root_size_m": 1, "max_depth": 0}
        cells = [cell(0, 0, depth=0)]
        segment = [(0, .5), (0, .5)]
        result = measure(cells, segment, 2**53, tree=tree, pose=(IDENTITY, [2**53, 0, 0]))
        self.assertEqual(result["distance_interval_m"], [2**53 - 1, 2**53])
        self.assertEqual(result["threshold_status"], "fail")

    def test_sparse_mixed_resolution_against_independent_polygon_overlay(self):
        random = Random(3405)
        for _ in range(35):
            cells, squares = [], []
            for depth in (1, 2):
                size = 4 // (1 << depth)
                for x, y in product(range(1 << depth), repeat=2):
                    if random.randrange(4) == 0:
                        squares.append(box(x * size, y * size, (x + 1) * size, (y + 1) * size))
                        cells.append(cell(x, y, 0 if depth == 1 else 3, depth=depth))
            if not cells:
                continue
            segment = [tuple(random.randrange(-4, 20) / 4 for _ in range(2)) for _ in range(2)]
            geom = Point(segment[0]) if segment[0] == segment[1] else LineString(segment)
            expected = unary_union(squares).boundary.distance(geom)
            low, high = measure(cells, segment)["distance_interval_m"]
            self.assertAlmostEqual(low, expected, places=13)
            self.assertAlmostEqual(high, expected, places=13)

    def test_reject_invalid_arguments(self):
        for segment, threshold in [([(1, 2)], None), ([(math.inf, 0), (0, 0)], None),
                                   ([(0, 0), (1, 1)], -1)]:
            with self.assertRaises(WorldError):
                measure([], segment, threshold)
        with self.assertRaisesRegex(WorldError, "aligned"):
            measure([], [[0, 0], [1, 1]], pose=(axis_angle_rotation("z", 30), [0, 0, 0]))
