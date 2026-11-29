from copy import deepcopy
import math
import unittest

from angrid.core.rotation import axis_angle_rotation, stored_axes
from angrid.geometry.queries.translation_preview import verify_translation


def assembly(name, shift, parent=None, axes=None):
    entity = {"id": name, "kind": "assembly", "geometry_version": 0,
              "local_cell": [0, 0, 0], "translation_m": shift}
    if parent is not None:
        entity["parent_id"] = parent
    if axes is not None:
        entity["rotation_axes"] = stored_axes(axes)
    return entity


def world(*entities):
    return {"format_version": 5, "version": 0, "parent_version": None, "unit": "m",
            "up_axis": "Z", "cell_size_m": .1, "entities": list(entities)}


def plane(normal, offset=0):
    return {"point_m": [0, 0, 0], "plane": {"kind": "plane", "point_m": [0, 0, 0], "normal": normal},
            "target_offset_m": offset}


class TranslationPreviewTests(unittest.TestCase):
    def test_rotated_parent_and_independent_fixed_sibling_readback(self):
        fixture = world(assembly("root", [1e16, 0, 0], axes=(-2, 1, 3)), assembly("m", [0, 0, 0], "root"),
                        assembly("fixed", [2, 0, 0], "root"))
        original = deepcopy(fixture)
        checked = verify_translation(fixture, "m", "fixed", [plane([1, 0, 0])], [0, 2, 0], 0,
                                     direction_world=[0, 13, 0], travel_range_m=[0, 2])
        self.assertTrue(checked["verified"], checked)
        self.assertEqual(checked["residuals_m"], [0])
        self.assertEqual(checked["actual_delta_world_m"], [0, 2, 0])
        self.assertEqual(fixture, original)

    def test_lost_delta_and_dropped_diagonal_component_fail_even_if_plane_passes(self):
        fixture = world(assembly("m", [1e16, 0, 0]))
        unchanged = verify_translation(fixture, "m", None, [plane([0, 1, 0])], [.001, 0, 0], .1,
                                       direction_world=[1, 0, 0])
        self.assertEqual(unchanged["reason"], "displacement_lost")
        dropped = verify_translation(fixture, "m", None, [plane([0, 1, 0], .001)], [.001, .001, 0], .1,
                                     direction_world=[1, 1, 0])
        self.assertEqual(dropped["reason"], "locked_direction_changed")
        self.assertEqual(dropped["residuals_m"], [0])
        self.assertEqual(dropped["actual_delta_world_m"], [0, .001, 0])
        self.assertEqual(dropped["displacement_error_m"], .001)
        self.assertAlmostEqual(dropped["off_axis_error_m"], .001 / math.sqrt(2))

    def test_inexact_oblique_rotation_at_positive_and_zero_tolerance(self):
        fixture = world(assembly("root", [10, 0, 0], axes=axis_angle_rotation("z", 37)),
                        assembly("m", [0, 0, 0], "root"))
        args = (fixture, "m", None, [plane([0, 0, 1])], [.2, .4, 0])
        self.assertTrue(verify_translation(*args, 1e-12, direction_world=[1, 2, 0])["verified"])
        self.assertFalse(verify_translation(*args, 0, direction_world=[1, 2, 0])["verified"])

    def test_descendant_reference_hard_travel_limits_and_all_residuals(self):
        fixture = world(assembly("m", [0, 0, 0]), assembly("child", [0, 0, 0], parent="m"))
        def preview(fixed=None, constraints=(), travel=None):
            return verify_translation(fixture, "m", fixed, constraints, [-2, 0, 0], .1,
                                      direction_world=[1, 0, 0], travel_range_m=travel)
        self.assertEqual(preview("child")["reason"], "fixed_frame_moves_with_entity")
        self.assertEqual(preview(travel=[-1.99, 0])["reason"], "stored_travel_outside_range")
        measured = preview(constraints=[plane([1, 0, 0], -2), plane([0, 1, 0], 3)])
        self.assertEqual(measured["reason"], "constraint_residual_exceeds_tolerance")
        self.assertEqual(measured["residuals_m"], [0, 3])

    def test_unrepresentable_edit_reports_readback_failure(self):
        fixture = world(assembly("m", [1e308, 0, 0]))
        checked = verify_translation(fixture, "m", None, [plane([1, 0, 0])], [1e308, 0, 0], .001,
                                     direction_world=[1, 0, 0])
        self.assertFalse(checked["verified"])
        self.assertEqual(checked["reason"], "translation_readback_failed")
