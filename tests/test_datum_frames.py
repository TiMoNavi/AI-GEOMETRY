import math
import unittest

from angrid.core.errors import WorldError
from angrid.core.rotation import axis_angle_rotation
from angrid.core.world import new_world
from angrid.geometry.queries.datum_frames import datum_frame_poses, transform_datum


class DatumFramesTests(unittest.TestCase):
    def test_nested_primitives_and_assemblies_keep_sibling_separation_at_a_distant_origin(self):
        base = {"geometry_version": 0, "local_cell": [0, 0, 0]}
        world = {**new_world(), "format_version": 4, "entities": [
            {**base, "id": "root", "kind": "assembly", "translation_m": [1e16, 1e16, 0],
             "rotation_axes": [-2, 1, 3]},
            {**base, "id": "branch", "kind": "assembly", "translation_m": [2, 0.001, 0],
             "rotation_axes": [-2, 1, 3], "parent_id": "root"},
            {**base, "id": "tip", "local_cell": [5, 2, 0], "translation_m": [0, 1, 0], "parent_id": "branch"},
            {**base, "id": "other", "translation_m": [1, 0, 0], "parent_id": "root"},
        ]}
        origin = {"kind": "point", "point_m": [0, 0, 0]}
        for source, target, expected in (("tip", "other", [0, 0.001, 0]),
                                          ("branch", "tip", [0, -1, 0]),
                                          ("other", "other", [0, 0, 0]),
                                          ("root", None, [1e16, 1e16, 0]),
                                          (None, "root", [-1e16, 1e16, 0]),
                                          (None, None, [0, 0, 0])):
            with self.subTest(source=source, target=target):
                poses = datum_frame_poses(world, source, target)
                self.assertEqual(transform_datum(origin, *poses)["point_m"], expected)

    def test_invalid_snapshot_frame_identifier(self):
        world = new_world()
        for invalid in ("", "   ", False, ["world"], {}, "missing"):
            with self.subTest(invalid=invalid), self.assertRaises(WorldError):
                datum_frame_poses(world, None, invalid)

    def test_local_axis_to_another_rotated_frame(self):
        source = {"translation_m": [10, 0, 0], "rotation_axes": [-2, 1, 3]}
        target = {"translation_m": [10, 3, 0], "rotation_axes": [1, -3, 2]}
        axis = {"kind": "axis", "point_m": [2, 0, 0], "direction": [3, 0, 0]}
        self.assertEqual(transform_datum(axis, source, target),
                         {"kind": "axis", "point_m": [0, 0, 1], "direction": [0, 0, -1]})

    def test_plane_round_trip_and_incidence_under_oblique_poses(self):
        source = {"translation_m": [1, 2, -8], "rotation_axes": axis_angle_rotation([1, 3, 2], 35)}
        target = {"translation_m": [7, 4, 3], "rotation_axes": axis_angle_rotation([0, 1, -3], -51)}
        plane = {"kind": "plane", "point_m": [1, 0, -1], "normal": [1, 2, -3]}
        incident = {"kind": "point", "point_m": [3, -1, -1]}
        moved = transform_datum(plane, source, target)
        sample = transform_datum(incident, source, target)["point_m"]
        self.assertAlmostEqual(sum((a - b) * n for a, b, n in zip(sample, moved["point_m"], moved["normal"])), 0)
        self.assertAlmostEqual(math.hypot(*moved["normal"]), 1)
        recovered = transform_datum(moved, target, source)
        for actual, expected in zip(recovered["point_m"], plane["point_m"]):
            self.assertAlmostEqual(actual, expected)
        for actual, source_component in zip(recovered["normal"], plane["normal"]):
            self.assertAlmostEqual(actual, source_component / math.sqrt(14))

    def test_world_direction_is_invariant_to_origin_and_normalizes_extreme_input(self):
        pose = {"translation_m": [1e308, -1e308, 7], "rotation_axes": [-2, 1, 3]}
        for component in (1.7e308, math.ulp(0.0)):
            with self.subTest(component=component):
                direction = {"kind": "direction", "direction": [component, component, 0]}
                result = transform_datum(direction, pose, None)
                self.assertAlmostEqual(result["direction"][0], -math.sqrt(0.5))
                self.assertAlmostEqual(result["direction"][1], math.sqrt(0.5))

    def test_submillimetre_detail_with_a_shared_large_origin(self):
        source = {"translation_m": [2**60 + 1, 2**60, 0]}
        target = {"translation_m": [2**60, 2**60, 0], "rotation_axes": [-2, 1, 3]}
        result = transform_datum({"kind": "point", "point_m": [0.00025, 0.0001, 3]}, source, target)
        self.assertEqual(result["point_m"], [0.0001, -1.00025, 3])

    def test_invalid_datum_and_frame(self):
        for invalid in (None, {"kind": []}, {"kind": "plane", "point_m": [0, 0, 0]},
                        {"kind": "axis", "point_m": [0, 0, 0], "direction": [0, 0, 0]},
                        {"kind": "point", "point_m": [True, 1, 2]}, {"kind": "point", "point_m": [math.inf, 0, 0]},
                        {"kind": "direction", "direction": [1, 2, 3], "normal": [0, 1, 0]}):
            with self.subTest(invalid=invalid), self.assertRaises(WorldError):
                transform_datum(invalid, None, None)
        datum = {"kind": "point", "point_m": [1e308, 0, 0]}
        for invalid in ({}, {"translation_m": [0, 1]}, {"translation_m": [0, 0, 0], "rotation_axes": [-1, 2, 3]},
                        {"translation_m": [1e308, 0, 0]}):
            with self.subTest(invalid=invalid), self.assertRaises(WorldError):
                transform_datum(datum, invalid, None)
