import json
import math
import unittest

from angrid.core.errors import WorldError
from angrid.geometry.queries.datum_constraints import measure_constraint


class DatumConstraintTests(unittest.TestCase):
    def test_point_distance_and_signed_plane_offset(self):
        point = {"kind": "point", "point_m": [3, 4, -2]}
        base = {"kind": "point", "point_m": [0, 0, -2]}
        result = measure_constraint(point, base, "coincident_points")
        self.assertEqual(result["distance_residual_m"], 5)
        self.assertEqual(result["witness"]["first_point_m"], point["point_m"])
        plane = {"kind": "plane", "point_m": [0, 0, 1], "normal": [0, 0, 1]}
        result = measure_constraint(point, plane, "point_plane_offset", -2)
        self.assertEqual(result["signed_offset_m"], -3)
        self.assertEqual(result["signed_residual_m"], -1)
        self.assertEqual(result["distance_residual_m"], 1)
        self.assertEqual(result["witness"]["projected_point_m"], [3, 4, 1])
        self.assertEqual(measure_constraint(point, dict(plane, normal=[0, 0, -1]),
                                           "point_plane_offset", 3)["distance_residual_m"], 0)

    def test_parallel_and_perpendicular_use_datum_geometry(self):
        line = {"kind": "axis", "point_m": [0, 0, 0], "direction": [-1, 0, 0]}
        reverse = {"kind": "direction", "direction": [1, 0, 0]}
        plane = {"kind": "plane", "point_m": [0, 0, 0], "normal": [0, 0, 1]}
        oblique = {"kind": "direction", "direction": [math.sqrt(3), 0, 1]}
        cases = [(line, reverse, 0), (line, plane, 0), (plane, oblique, 30),
                 (plane, dict(plane, normal=[1, 0, 0]), 90)]
        for a, b, angle in cases:
            with self.subTest(a=a, b=b):
                self.assertAlmostEqual(measure_constraint(a, b, "parallel")["angle_residual_deg"], angle)
                self.assertAlmostEqual(measure_constraint(b, a, "perpendicular")["angle_residual_deg"], 90 - angle)
        almost_normal = {"kind": "direction", "direction": [1e-20, 0, 1]}
        small = measure_constraint(plane, almost_normal, "perpendicular")["angle_residual_deg"]
        self.assertAlmostEqual(small / math.degrees(1e-20), 1)

    def test_coplanar_parallel_separation_and_tilt(self):
        plane = {"kind": "plane", "point_m": [0, 0, 0], "normal": [0, 0, 1]}
        offset = dict(plane, point_m=[10, 5, 2], normal=[0, 0, -1])
        separated = measure_constraint(plane, offset, "coplanar")
        self.assertEqual((separated["angle_residual_deg"], separated["distance_residual_m"]), (0, 2))
        tilted = dict(plane, point_m=[0, 0, 2], normal=[1, 0, 0])
        intersecting = measure_constraint(plane, tilted, "coplanar")
        self.assertEqual(intersecting["distance_metric"], "max_anchor_to_opposite_datum")
        self.assertEqual(intersecting["witness"]["first_anchor_to_second"]["distance_m"], 0)
        self.assertEqual(intersecting["witness"]["second_anchor_to_first"]["distance_m"], 2)
        self.assertEqual((intersecting["angle_residual_deg"], intersecting["distance_residual_m"]), (90, 2))

    def test_coaxial_lateral_offsets_and_angular_mismatch(self):
        a = {"kind": "axis", "point_m": [2, 3, 4], "direction": [1, 0, 0]}
        b = dict(a, point_m=[9, 3, 4], direction=[-1, 0, 0])
        matched = measure_constraint(a, b, "coaxial")
        self.assertEqual((matched["angle_residual_deg"], matched["distance_residual_m"]), (0, 0))
        tilted = dict(a, direction=[0, 1, 0])
        turning = measure_constraint(a, tilted, "coaxial")
        self.assertEqual((turning["angle_residual_deg"], turning["distance_residual_m"]), (90, 0))
        b["point_m"] = [9, 6, 8]
        separated = measure_constraint(a, b, "coaxial")
        self.assertEqual(separated["distance_residual_m"], 5)
        self.assertEqual(separated["witness"]["first_anchor_to_second"]["projected_point_m"], [2, 6, 8])

    def test_huge_distance_along_axis_preserves_transverse_metric(self):
        a = {"kind": "axis", "point_m": [-1e308, 1, 0], "direction": [1, 0, 0]}
        b = dict(a, point_m=[1e308, 0, 0])
        result = measure_constraint(a, b, "coaxial")
        self.assertEqual(result["distance_residual_m"], 1)
        self.assertEqual(result["witness"]["second_anchor_to_first"]["projected_point_m"], [1e308, 1, 0])
        json.dumps(result, allow_nan=False)
        plane = {"kind": "plane", "normal": [1, 0, 0], "point_m": b["point_m"]}
        with self.assertRaises(WorldError):
            measure_constraint({"kind": "point", "point_m": a["point_m"]}, plane, "point_plane_offset")

    def test_millimetre_offsets_survive_distant_frame_origin(self):
        pose = {"translation_m": [1e16, 0, 0]}
        fields = {"point": {}, "plane": {"normal": [1, 0, 0]}, "axis": {"direction": [0, 1, 0]}}
        for relation, first, second in [("coincident_points", "point", "point"),
                                        ("point_plane_offset", "point", "plane"),
                                        ("coplanar", "plane", "plane"), ("coaxial", "axis", "axis")]:
            with self.subTest(relation=relation):
                local = {"kind": first, "point_m": [0.001, 0, 0], **fields[first]}
                world = {"kind": second, "point_m": [1e16, 0, 0], **fields[second]}
                result = measure_constraint(local, world, relation, first_pose=pose)
                self.assertEqual(result["distance_residual_m"], 0.001)
                json.dumps(result, allow_nan=False)
                if relation == "coincident_points":
                    # Both witnesses round to the same binary64 world coordinate.
                    self.assertEqual(result["witness"]["first_point_m"], result["witness"]["second_point_m"])

    def test_millimetre_residual_against_large_signed_target(self):
        for sign in (-1, 1):
            with self.subTest(sign=sign):
                pose = {"translation_m": [sign * 1e16, 0, 0]}
                local = {"kind": "point", "point_m": [0.001, 0, 0]}
                world = {"kind": "plane", "point_m": [0, 0, 0], "normal": [1, 0, 0]}
                result = measure_constraint(local, world, "point_plane_offset", sign * 1e16, first_pose=pose)
                self.assertEqual(result["signed_residual_m"], 0.001)

    def test_invalid_inputs_raise_domain_errors(self):
        point = {"kind": "point", "point_m": [0, 0, 0]}
        plane = {"kind": "plane", "point_m": [0, 0, 0], "normal": [1, 1, 1]}
        cases = [(point, point, "unknown", 0), (point, point, "parallel", 0),
                 (point, point, "coincident_points", 2), (plane, point, "point_plane_offset", 0),
                 (plane, plane, "coaxial", 0), (point, plane, "point_plane_offset", float("nan")),
                 (point, dict(plane, normal=[0, 0, 0]), "point_plane_offset", 0),
                 (point, plane, "point_plane_offset", True),
                 (dict(point, point_m=[10**500, 0, 0]), point, "coincident_points", 0)]
        for args in cases:
            with self.subTest(args=args), self.assertRaises(WorldError):
                measure_constraint(*args)
