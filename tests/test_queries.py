from copy import deepcopy
from decimal import Decimal, localcontext
from fractions import Fraction
from pathlib import Path
import unittest

from angrid.geometry.editing.operations import generate_stack
from angrid.geometry.queries.queries import query_cube_clearance
from angrid.core.errors import WorldError
from angrid.core.world import load_world


ROOT = Path(__file__).resolve().parents[1]


class CubeClearanceTests(unittest.TestCase):
    def setUp(self):
        self.world = generate_stack(load_world(ROOT / "examples/m1/empty.json"), 0)
        self.entity_id = "cube-1-1-1"

    def test_signed_clearance_classifies_interior_surface_and_exterior(self):
        original = deepcopy(self.world)
        cases = [
            ([.375, .375, .375], -0.125, "inside"),
            ([.5, .375, .375], 0, "surface"),
            ([.625, .375, .375], 0.125, "outside"),
        ]
        for point, distance, verdict in cases:
            with self.subTest(point=point):
                result = query_cube_clearance(self.world, self.entity_id, point)
                self.assertEqual(result["verdict"], verdict)
                self.assertEqual(result["interval_m"], [distance, distance])
                self.assertEqual(result["exact_distance_m"], distance)
                self.assertEqual(result["stop_reason"], "exact_geometry")
                self.assertEqual(result["visited_nodes"], 1)
                self.assertEqual(result["world_version"], self.world["version"])
                self.assertEqual(result["geometry_version"], 0)
                self.assertEqual(result["evidence"]["method"], "analytic_axis_aligned_cube")
        self.assertEqual(self.world, original)

    def test_diagonal_distance_interval_contains_the_exact_binary_input(self):
        point = [.55, .55, .375]
        result = query_cube_clearance(
            self.world, self.entity_id, point,
            {"epsilon_m": 1e-9, "max_cells": 1, "source_policy": "exact_v1_cube"},
        )
        offsets = [Fraction.from_float(point[axis]) - Fraction(1, 2) for axis in (0, 1)]
        squared = sum((offset * offset for offset in offsets), Fraction())
        low, high = result["interval_m"]
        self.assertGreater(low, 0)
        self.assertLessEqual(Fraction.from_float(low) ** 2, squared)
        self.assertGreaterEqual(Fraction.from_float(high) ** 2, squared)
        with localcontext() as context:
            context.prec = 80
            truth = (Decimal(squared.numerator) / Decimal(squared.denominator)).sqrt()
        self.assertLessEqual(Decimal.from_float(low), truth)
        self.assertGreaterEqual(Decimal.from_float(high), truth)
        self.assertEqual(result["query_options"]["max_cells"], 1)
        self.assertEqual(result["stop_reason"], "exact_geometry")
        self.assertLessEqual(result["interval_width_m"], result["query_options"]["epsilon_m"])

    def test_super_double_resolution_returns_a_float_limit_instead_of_faking_tolerance(self):
        result = query_cube_clearance(
            self.world, self.entity_id, [.55, .55, .375], {"epsilon_m": 1e-300, "max_cells": 1}
        )
        self.assertGreater(result["interval_width_m"], 1e-300)
        self.assertFalse(result["met_tolerance"])
        self.assertEqual(result["stop_reason"], "float_output_precision")
        self.assertEqual(result["verdict"], "outside")

    def test_entity_local_cell_and_translation_define_the_world_cube(self):
        entity = deepcopy(self.world["entities"][0])
        entity.update(local_cell=[-2, 1, 0], translation_m=[1.0, -.25, 3.0])
        world = {**self.world, "entities": [entity]}
        result = query_cube_clearance(world, entity["id"], [.625, .125, 3.125])
        self.assertEqual(result["verdict"], "inside")
        self.assertEqual(result["exact_distance_m"], -.125)
        self.assertEqual(result["evidence"]["bounds_m"], [[.5, 0.0, 3.0], [.75, .25, 3.25]])

    def test_missing_voxel_payload_and_invalid_requests_fail_explicitly(self):
        with self.assertRaisesRegex(WorldError, "not a voxel-only geometry payload"):
            query_cube_clearance(self.world, self.entity_id, [.375] * 3,
                                 {"source_policy": "voxel_only"})
        invalid = [
            ("missing", [.375] * 3, None),
            (self.entity_id, [0, 0], None),
            (self.entity_id, [.375] * 3, {"epsilon_m": 0}),
            (self.entity_id, [.375] * 3, {"max_cells": True}),
            (self.entity_id, [.375] * 3, {"unused": True}),
        ]
        for entity_id, point, options in invalid:
            with self.subTest(entity_id=entity_id, point=point, options=options):
                with self.assertRaises(WorldError):
                    query_cube_clearance(self.world, entity_id, point, options)


if __name__ == "__main__":
    unittest.main()
