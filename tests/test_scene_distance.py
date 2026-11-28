from copy import deepcopy
from fractions import Fraction
from math import sqrt
from pathlib import Path
import unittest

from angrid.geometry.editing.operations import generate_stack
from angrid.geometry.queries.scene_distance import query_scene_distance
from angrid.core.world import load_world, validate_world


ROOT = Path(__file__).resolve().parents[1]


def make_world(corners):
    initial = load_world(ROOT / "examples/m1/empty.json")
    world = {**initial, "entities": [
        {"id": f"cube-{index}", "geometry_version": 0, "local_cell": [0, 0, 0],
         "translation_m": list(corner)}
        for index, corner in enumerate(corners)
    ]}
    validate_world(world)
    return world


def exact_minimum_squared(world, point):
    point = tuple(Fraction(value) for value in point)
    size = Fraction(world["cell_size_m"])
    distances = []
    for entity in world["entities"]:
        low = tuple(size * cell + Fraction(shift)
                    for cell, shift in zip(entity["local_cell"], entity["translation_m"]))
        high = tuple(value + size for value in low)
        nearest = tuple(min(max(value, a), b) for value, a, b in zip(point, low, high))
        distances.append(sum((a - b) ** 2 for a, b in zip(point, nearest)))
    return min(distances)


class SceneDistanceTests(unittest.TestCase):
    def test_empty_scene_is_explicit(self):
        world = load_world(ROOT / "examples/m1/empty.json")
        result = query_scene_distance(world, [.1, .2, .3])
        self.assertEqual(result["verdict"], "empty")
        self.assertEqual(result["stop_reason"], "empty_world")
        self.assertIsNone(result["interval_m"])
        self.assertIsNone(result["evidence"]["witness_entity_id"])
        self.assertEqual(result["visited_nodes"], 0)

    def test_scene_bounds_include_entity_local_address_and_translation(self):
        world = make_world([[1.0, -.25, 3.0]])
        world["entities"][0]["local_cell"] = [-2, 1, 0]
        result = query_scene_distance(world, [.9, .2, 3.4], {"max_cells": 1})
        # The cube spans [0.5,.75] x [0,.25] x [3,3.25].
        exact_squared = exact_minimum_squared(world, [.9, .2, 3.4])
        low, high = result["interval_m"]
        self.assertLessEqual(Fraction(low) ** 2, exact_squared)
        self.assertGreaterEqual(Fraction(high) ** 2, exact_squared)
        self.assertEqual(result["evidence"]["witness_entity_id"], "cube-0")
        self.assertEqual(result["verdict"], "outside")

    def test_overlapping_cubes_and_surface_points_have_zero_distance(self):
        world = make_world([[0, 0, 0], [.125, 0, 0]])
        for point in ([.2, .125, .125], [.25, .1, .1], [.375, .125, .125]):
            with self.subTest(point=point):
                result = query_scene_distance(world, point, {"epsilon_m": 1e-9, "max_cells": 3})
                self.assertEqual(result["interval_m"], [0, 0])
                self.assertEqual(result["verdict"], "inside_or_surface")
                self.assertEqual(result["evidence"]["witness_point_m"], point)

    def test_increasing_budget_tightens_a_conservative_interval_around_truth(self):
        world = generate_stack(load_world(ROOT / "examples/m1/empty.json"), 0)
        point = [1, 1, 1]
        truth_sq = exact_minimum_squared(world, point)
        expected = sqrt(float(truth_sq))
        results = [query_scene_distance(
            world, point, {"epsilon_m": .2, "max_cells": budget}
        ) for budget in (1, 3, 7)]
        widths = [result["interval_width_m"] for result in results]
        self.assertEqual(widths, sorted(widths, reverse=True), widths)
        self.assertLess(widths[-1], widths[0])
        for budget, result in zip((1, 3, 7), results):
            low, high = result["interval_m"]
            self.assertLessEqual(Fraction.from_float(low) ** 2, truth_sq)
            self.assertGreaterEqual(Fraction.from_float(high) ** 2, truth_sq)
            self.assertLessEqual(result["visited_nodes"], budget)
            self.assertIsNotNone(result["evidence"]["witness_entity_id"])
            self.assertEqual(result["verdict"], "outside")
        self.assertAlmostEqual(results[-1]["interval_m"][0], expected, places=14)
        self.assertEqual(results[0]["stop_reason"], "node_budget_reached")
        self.assertEqual(results[-1]["stop_reason"], "tolerance_reached")

    def test_exact_inside_result_and_query_options_do_not_change_world(self):
        world = make_world([[0, 0, 0], [0, 0, 0]])
        original = deepcopy(world)
        result = query_scene_distance(world, [.125, .125, .125],
                                      {"epsilon_m": .001, "max_cells": 3})
        self.assertEqual(result["interval_m"], [0, 0])
        self.assertEqual(result["visited_nodes"], 0)
        self.assertEqual(result["evidence"]["point_location_tests"], 2)
        self.assertEqual(result["stop_reason"], "exact_geometry")
        self.assertEqual(result["query_options"], {
            "epsilon_m": .001, "max_cells": 3, "source_policy": "exact_v1_cube",
        })
        self.assertEqual(world, original)


if __name__ == "__main__":
    unittest.main()
