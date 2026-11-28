import json
import math
import unittest

from angrid.core.errors import WorldError
from angrid.geometry.queries.datum_translation import solve_translation


def constraint(normal, target=0, *, point=(0, 0, 0), anchor=(0, 0, 0)):
    return {"point_m": list(point), "plane": {"kind": "plane", "normal": list(normal), "point_m": list(anchor)},
            "target_offset_m": target}


def solve(constraints, direction=(1, 0, 0), **kwargs):
    options = {"moving_pose": None, "fixed_pose": None, "fixed_world_pose": None, "tolerance_m": 0}
    return solve_translation(constraints, direction, **{**options, **kwargs})


class DatumTranslationTests(unittest.TestCase):
    def test_multiple_signed_bands_select_closest_to_zero(self):
        result = solve([constraint([1, 0, 0], -3), constraint([-2, 0, 0], 4)], tolerance_m=1)
        self.assertEqual(result["solution_status"], "feasible")
        self.assertEqual(result["travel_interval_m"], [-4, -3])
        self.assertEqual(result["translation_world_m"], [-3, 0, 0])
        self.assertEqual(result["signed_travel_m"], -3)
        self.assertEqual([r["constraint_index"] for r in result["constraint_results"]], [0, 1])

    def test_oblique_motion_and_scaled_normals(self):
        # 3:4:0 is a unit world direction after division by 5.
        result = solve([constraint([6, 8, 0], 5), constraint([2, 0, 0], 3)], [3, 4, 0])
        self.assertEqual(result["solution_status"], "feasible")
        self.assertEqual(result["travel_interval_m"], [5, 5])
        self.assertEqual(result["translation_world_m"], [3, 4, 0])

    def test_conflicting_intervals_name_limiting_sources_and_travel_range(self):
        result = solve([constraint([1, 0, 0], 1), constraint([1, 0, 0], 3)])
        self.assertEqual(result["solution_status"], "infeasible")
        self.assertEqual(result["conflicting_constraint_indices"], [0, 1])
        self.assertIsNone(result["translation_world_m"])
        bounded = solve([constraint([1, 0, 0], 1)], travel_range_m=[1.25, 2])
        self.assertEqual(bounded["conflicting_constraint_indices"], [0])
        self.assertTrue(bounded["travel_range_conflict"])
        self.assertEqual(solve([constraint([1, 0, 0], 1)], travel_range_m=[1, 1])["signed_travel_m"], 1)

    def test_parallel_motion_can_be_unrestricted_or_impossible(self):
        tangent = [constraint([8, -6, 0], point=[3, 4, 0])]
        free = solve(tangent, [3, 4, 0])
        self.assertEqual(free["travel_interval_m"], [None, None])
        self.assertEqual(free["signed_travel_m"], 0)
        self.assertEqual(solve(tangent, [3, 4, 0], travel_range_m=[5, 9])["signed_travel_m"], 5)
        impossible = solve([constraint([8, -6, 0], 1)], [3, 4, 0])
        self.assertEqual(impossible["conflicting_constraint_indices"], [0])
        self.assertEqual(impossible["solution_status"], "infeasible")

    def test_rotated_fixed_frame_and_large_shared_origin(self):
        rotation = [-2, 1, 3]
        fixed = {"translation_m": [1e16, 1e16, 0], "rotation_axes": rotation}
        moving = {"translation_m": [1e16, 1e16, 0]}
        result = solve([constraint([1, 0, 0], 0.002, point=[0, 0.001, 0])], [0, 1, 0],
                       moving_pose=moving, fixed_pose=fixed, fixed_world_pose=fixed)
        self.assertEqual(result["translation_world_m"], [0, 0.001, 0])

    def test_grazing_direction_and_representability(self):
        # Each offset band and the travel range must hold for the actual vector.
        direction = [1, 1 - 2**-40, 0]
        result = solve([constraint([1, -1, 0], target=1)], direction, tolerance_m=0.001)
        self.assertEqual(result["solution_status"], "feasible")
        x, y, _ = result["translation_world_m"]
        self.assertLessEqual(abs((x - y) / math.sqrt(2) - 1), 0.001)
        self.assertEqual(solve([constraint([1, 0, 0], 1)], [1, 1, 0])["solution_status"], "unresolved")
        outside = solve([constraint([0, 1, 0], 1)], [1, math.ulp(0.0), 0])
        self.assertEqual(outside["solution_status"], "unresolved")
        json.dumps(outside, allow_nan=False)

    def test_unrepresentable_bounds_still_allow_a_zero_witness(self):
        direction = [1, math.ulp(0.0), 0]
        found = solve([constraint([0, 1, 0])], direction, tolerance_m=1)
        self.assertEqual(found["solution_status"], "feasible")
        self.assertEqual(found["signed_travel_m"], 0)
        self.assertEqual(found["travel_interval_m"], [None, None])
        self.assertEqual(found["travel_bound_status"], ["finite_outside_numeric_range"] * 2)

    def test_preview_retries_inside_and_reports_last_rejection(self):
        band = [constraint([1, 0, 0], 2)]
        def preview(vector):
            return {"verified": vector[0] > 1.5, "reason": "offset_rounded_outside", "x": vector[0]}

        result = solve(band, tolerance_m=1, verify_candidate=preview)
        self.assertEqual(result["solution_status"], "feasible")
        self.assertEqual(result["preview"]["x"], result["signed_travel_m"])
        self.assertGreater(result["signed_travel_m"], 1.5)
        failure = solve(band, tolerance_m=1, travel_range_m=[1, 1.5], verify_candidate=preview)
        self.assertEqual(failure["solution_status"], "unresolved")
        self.assertEqual(failure["stop_reason"], "offset_rounded_outside")
        self.assertEqual(failure["preview"]["x"], 1.5)
        self.assertIsNone(failure["translation_world_m"])

    def test_invalid_inputs(self):
        valid = constraint([1, 0, 0])
        for entries, direction, options in (
            ([], [1, 0, 0], {}), ([valid] * 65, [1, 0, 0], {}), ([valid], [0, 0, 0], {}),
            ([{**valid, "extra": 1}], [1, 0, 0], {}), ([constraint([0, 0, 0])], [1, 0, 0], {}),
            ([valid], [1, 0, 0], {"tolerance_m": -1}), ([valid], [1, 0, 0], {"travel_range_m": [0, math.inf]}),
            ([valid], [1, 0, 0], {"travel_range_m": [2, 1]}), ([constraint([1, 0, 0], True)], [1, 0, 0], {}),
        ):
            with self.subTest(entries=entries[:1], options=options), self.assertRaises(WorldError):
                solve(entries, direction, **options)
