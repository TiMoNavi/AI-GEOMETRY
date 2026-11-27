"""Check that ordinary task language finds observations and motion queries."""

import unittest

from angrid.tool_discovery import search_tools
from angrid.tools import tool_definitions


class IntentDiscoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = tool_definitions()

    def candidates(self, query):
        results = search_tools(self.catalog, query)
        self.assertLessEqual(len(results), 6)
        return [item["name"] for item in results]

    def test_door_motion_depends_on_requested_relationship(self):
        cases = {
            "这把椅子会挡住开门吗": "motion-check-rotation",
            "门能从闭合位开到九十度吗": "motion-check-rotation",
            "Does this door swing clear?": "motion-check-rotation",
            "Can this door open?": "motion-check-rotation",
            "门能不能打开": "motion-check-rotation",
            "开门时会不会被椅子挡住": "motion-check-rotation",
            "Is the sliding door blocked?": "motion-check-translation",
            "推拉门能不能打开": "motion-check-translation",
            "推拉门中途会不会卡住": "motion-check-translation",
            "家具占地边缘到门洞底边的距离": "geometry-measure-projection-distance",
            "到打开的门洞底边的投影距离": "geometry-measure-projection-distance",
            "distance from the footprint to an open doorway": "geometry-measure-projection-distance",
            "measure the distance to the doorway": "geometry-measure-projection-distance",
        }
        for query, expected in cases.items():
            with self.subTest(query=query):
                self.assertEqual(self.candidates(query)[0], expected)

    def test_anonymous_shape_requests_find_spatial_evidence(self):
        for query in ("窗户和画框怎么区分", "这面墙是窗户还是画", "distinguish a window from a picture frame", "is this wall a window or a picture"):
            with self.subTest(query=query):
                candidates = self.candidates(query)
                self.assertIn("analyze_geometry_components", candidates)
                self.assertIn("geometry-observe-cells", candidates)

    def test_interface_search_registration_and_travel(self):
        for query in ("哪里有互补的接口", "find complementary interfaces", "火箭发射台怎么对接", "how do I dock the rocket to the launch pad"):
            with self.subTest(query=query):
                candidates = self.candidates(query)
                self.assertIn("geometry-analyze-recesses", candidates)
                self.assertIn("geometry-measure-section", candidates)
        for query in ("两组对应点怎么配准", "align two unordered point sets"):
            with self.subTest(query=query):
                self.assertEqual(self.candidates(query)[0], "geometry-match-planar-landmarks")
        for query in ("插入时中途会碰到吗", "slide into the socket without collision"):
            with self.subTest(query=query):
                self.assertEqual(self.candidates(query)[0], "motion-check-translation")
