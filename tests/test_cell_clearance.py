from itertools import product
import math
from random import Random
from types import SimpleNamespace
import unittest

from angrid.core.errors import WorldError
from angrid.core.rotation import IDENTITY, axis_angle_rotation
from angrid.geometry.assets.voxel_assets import _decode_morton
from angrid.geometry.queries.cell_clearance import measure_material_clearance
from angrid.geometry.queries.indexed_clearance import IndexedClearance


TREE = {"origin_m": [0, 0, 0], "root_size_m": 4, "max_depth": 2}
IDENTITY_POSE = (IDENTITY, [0, 0, 0])


def walk(states, frontier=()):
    return {"cells": [{"depth": depth, "morton": key, "state": state} for depth, key, state in states],
            "frontier": [{"depth": depth, "morton": key} for depth, key in frontier]}


def measure(a, b, *, tree_a=TREE, tree_b=TREE, pose_b=IDENTITY_POSE, budget=1000):
    return measure_material_clearance(tree_a, a, IDENTITY_POSE, tree_b, b, pose_b, max_pairs=budget)


class CellClearanceTests(unittest.TestCase):
    def test_competing_pairs_and_strict_budget(self):
        moving = walk([(2, 0, "solid"), (2, 7, "solid"), (2, 8, "boundary")])
        fixed = walk([(2, 11, "solid")])
        one = measure(moving, fixed, budget=1)
        self.assertEqual(one["pair_tests"], 1)
        self.assertEqual(one["stop_reason"], "pair_budget_reached")
        self.assertEqual(one["interference"]["status"], "unresolved")
        result = measure(moving, fixed)
        self.assertEqual(result["distance_interval_m"], [0, 1])
        self.assertEqual(result["upper_witness"]["a"]["morton"], 7)
        self.assertEqual(result["lower_candidate"]["a"]["morton"], 8)
        self.assertLessEqual(result["distance_interval_m"][1], one["distance_interval_m"][1])

    def test_budget_frontier_and_missing_material(self):
        solid = walk([(2, 8, "solid")])
        possible = walk([], [(2, 0)])
        result = measure(solid, possible)
        self.assertEqual(result["distance_interval_m"], [1, None])
        self.assertEqual(result["stop_reason"], "selection_budget_reached")
        self.assertEqual(result["interference"]["status"], "separated")
        self.assertIsNone(result["upper_witness"])
        self.assertEqual(result["observed_solid_witness"], {"moving": True, "fixed": False})
        for empty in (walk([]), walk([(0, 0, "empty")])):
            report = measure(solid, empty)
            self.assertEqual(report["stop_reason"], "empty_material_cover")
            self.assertEqual(report["interference"]["status"], "empty")

    def test_containment_is_zero_material_clearance(self):
        result = measure(walk([(0, 0, "solid")]), walk([(2, 7, "solid")]))
        self.assertEqual(result["distance_interval_m"], [0, 0])
        self.assertEqual(result["observed_solid_witness"], {"moving": True, "fixed": True})
        self.assertEqual(result["distance_kind"], "material_set")
        self.assertEqual(result["interference"]["status"], "positive_volume_overlap")

    def test_strict_interior_witness_and_lower_dimensional_contact(self):
        unit = {"origin_m": [0, 0, 0], "root_size_m": 1, "max_depth": 0}
        solid = walk([(0, 0, "solid")])
        for shift in ([1, 0, 0], [1, 1, 0], [1, 1, 1]):
            result = measure(solid, solid, tree_a=unit, tree_b=unit, pose_b=(IDENTITY, shift))
            self.assertEqual(result["interference"]["status"], "unresolved")
            self.assertEqual(result["distance_interval_m"], [0, 0])
        tilt = axis_angle_rotation("z", 30)
        for shift, expected in (([0.99, 0.2, 0], "positive_volume_overlap"), ([0.11, 0.3, 1], "unresolved")):
            result = measure(solid, solid, tree_a=unit, tree_b=unit, pose_b=(tilt, shift))
            self.assertEqual(result["interference"]["status"], expected)
        unknown = measure(walk([], [(0, 0)]), solid)
        self.assertEqual(unknown["interference"]["status"], "unresolved")

    def test_rotated_solid_boxes_have_attainable_witnesses(self):
        unit = {"origin_m": [0, 0, 0], "root_size_m": 1, "max_depth": 0}
        full = walk([(0, 0, "solid")])
        result = measure(full, full, tree_a=unit, tree_b=unit,
                         pose_b=(axis_angle_rotation("z", 45), [3, 0, 0]))
        low, high = result["distance_interval_m"]
        self.assertAlmostEqual(low, 2 - math.sqrt(0.5))
        self.assertAlmostEqual(high, low)
        first, second = (result["upper_witness"][k]["world_point_m"] for k in ("a", "b"))
        self.assertAlmostEqual(math.dist(first, second), high)

    def test_budget_bounds_against_dense_axis_aligned_control(self):
        rng = Random(41)
        for _ in range(12):
            moving, fixed = (rng.sample(range(64), 6) for _ in range(2))
            choices = [(2, k, "solid" if i % 2 == 0 else "boundary") for i, k in enumerate(moving)]
            targets = [(2, k, "solid" if i % 2 == 0 else "boundary") for i, k in enumerate(fixed)]
            def closest(first, second):
                return min(math.sqrt(sum(max(abs(a - b) - 1, 0) ** 2 for a, b in
                                         zip(_decode_morton(i, 2), _decode_morton(j, 2))))
                           for i, j in product(first, second))
            reference_lower = closest(moving, fixed)
            reference_upper = closest(moving[::2], fixed[::2])
            for budget in (1, 7, 30, 1000):
                report = measure(walk(choices), walk(targets), budget=budget)
                lo, hi = report["distance_interval_m"]
                self.assertLessEqual(report["pair_tests"], budget)
                self.assertLessEqual(lo, reference_lower)
                self.assertGreaterEqual(hi, reference_upper)
            self.assertAlmostEqual(lo, reference_lower)
            self.assertAlmostEqual(hi, reference_upper)

    def test_invalid_pair_budget(self):
        with self.assertRaises(WorldError):
            measure(walk([]), walk([]), budget=False)

    def test_first_solid_pair_seeds_upper_bound_before_broad_phase_finishes(self):
        tree = {**TREE, "max_depth": 3, "default_leaf_state": "empty"}
        def target(x, has_solid):
            reads = set()
            def read(depth, key):
                self.assertNotIn((depth, key), reads)
                reads.add((depth, key))
                if depth < 3:
                    return {"child_mask": 255}
                return {"state": "solid" if has_solid and key == 7 else "boundary"}
            return SimpleNamespace(tree=tree, pose=(IDENTITY, [x, 0, 0]), regions=None, read_node=read), reads
        for has_solid in (True, False):
            a, read_a = target(0, True)
            b, read_b = target(8, has_solid)
            search = IndexedClearance(a, b)
            events = []
            page, more = search.advance(max_nodes=32, max_pairs=1, events=events)
            self.assertTrue(more)
            self.assertTrue(events)
            self.assertTrue(all({item["role"] for item in event["targets"]} == {"moving", "obstacle"}
                                for event in events))
            self.assertTrue(any(event["action"] in {"visit", "expand", "measure"} for event in events))
            self.assertLessEqual(max(len(read_a), len(read_b)), 32)
            self.assertLessEqual(page["pair_tests"], 1)
            self.assertEqual(page["distance_interval_m"][1], 7.5 if has_solid else None)
            if has_solid:
                self.assertEqual([page["upper_witness"][side]["morton"] for side in ("a", "b")], [7, 7])

    def test_distance_events_report_metres_and_the_actual_material_witness(self):
        tree = {"origin_m": [0, 0, 0], "root_size_m": 1, "max_depth": 0}

        def target(x):
            return SimpleNamespace(tree=tree, pose=(IDENTITY, [x, 0, 0]), regions=None,
                                   read_node=lambda depth, key: {"state": "solid"})

        search = IndexedClearance(target(0), target(3))
        events = []
        search.advance(max_nodes=8, max_pairs=8, events=events)

        measurement = next(event for event in events if event["action"] == "measure" and "evidence" in event)
        points = measurement["evidence"]["points"]
        self.assertEqual(measurement["distance_unit"], "m")
        self.assertAlmostEqual(measurement["lower_bound_m"], 2)
        self.assertAlmostEqual(measurement["upper_witness_m"], 2)
        self.assertAlmostEqual(math.dist(points[0], points[1]), 2)

    def test_paged_indexed_search_matches_dense_control_and_reads_each_node_at_most_once(self):
        rng = Random(20)
        tree = {**TREE, "default_leaf_state": "empty"}

        def target(cells, pose):
            stored = {}
            seen = set()
            for depth, key, state in cells:
                stored[depth, key] = {"state": state}
                while depth:
                    depth, parent = depth - 1, key >> 3
                    record = stored.setdefault((depth, parent), {"child_mask": 0})
                    record["child_mask"] |= 1 << (key & 7)
                    key = parent
            def read(depth, key):
                self.assertNotIn((depth, key), seen)
                seen.add((depth, key))
                return stored[depth, key]
            return SimpleNamespace(tree=tree, pose=pose, regions=None, read_node=read)

        for angle in (0, 28):
            a, b = [[(2, k, "solid" if i % 2 else "boundary") for i, k in enumerate(rng.sample(range(64), 8))]
                    for _ in range(2)]
            pose = (axis_angle_rotation("z", angle), [3.5, .25, .5])
            reference = measure(walk(a), walk(b), pose_b=pose)["distance_interval_m"]
            search = IndexedClearance(target(a, IDENTITY_POSE), target(b, pose))
            floor, ceiling = 0., math.inf
            for _ in range(1024):
                report, more = search.advance(max_nodes=1, max_pairs=5)
                lo, hi = report["distance_interval_m"]
                self.assertGreaterEqual(lo, floor)
                self.assertLessEqual(lo, reference[0])
                self.assertLessEqual(report["pair_tests"], 5)
                if hi is not None:
                    self.assertLessEqual(hi, ceiling)
                    self.assertGreaterEqual(hi, reference[1])
                    ceiling = hi
                floor = lo
                if not more:
                    break
            self.assertFalse(more)
            self.assertEqual(report["distance_interval_m"], reference)
