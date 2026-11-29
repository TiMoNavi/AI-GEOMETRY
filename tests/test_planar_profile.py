"""Equal-area profiles derived through the public session tool."""

from contextlib import closing
import math
import unittest

from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.world import read_json


class PlanarProfileTests(unittest.TestCase):
    def test_concave_translated_ring_and_explicit_center(self):
        origin = 2**31
        points = [[origin + x, y] for x, y in [(0, 0), (2, 0), (2, 1), (1, 1), (1, 2), (0, 2)]]
        with closing(Session(read_json(EMPTY_WORLD))) as session:
            for ring in (points, list(reversed(points + points[:1]))):
                result = session.invoke("geometry-derive-equal-area-profile",
                                        {"outline_uv_m": ring, "target_shape": "circle"})
                self.assertEqual(result["status"], "ok", result)
                measurement = result["result"]
                self.assertEqual(measurement["source_area_m2"], 3)
                circle = measurement["analytic_profile"]
                self.assertEqual(circle["center_uv_m"], [origin + 5 / 6, 5 / 6])
                self.assertAlmostEqual(math.pi * circle["radius_m"] ** 2, 3)
            result = session.invoke("geometry-derive-equal-area-profile",
                                    {"outline_uv_m": points, "target_shape": "square", "center_uv_m": [10, 0]})
            square = result["result"]["analytic_profile"]
            self.assertEqual(square["center_uv_m"], [10, 0])
            self.assertAlmostEqual(square["side_m"] ** 2, 3)
            self.assertEqual(session.world["version"], 0)

    def test_invalid_source_rings(self):
        with closing(Session(read_json(EMPTY_WORLD))) as session:
            for ring in ([[0, 0], [1, 1], [0, 1], [1, 0]], [[0, 0], [1, 2], [2, 4]]):
                result = session.invoke("geometry-derive-equal-area-profile",
                                        {"outline_uv_m": ring, "target_shape": "circle"})
                self.assertEqual(result["status"], "failed")
                self.assertEqual(result["error_code"], "invalid_arguments")
