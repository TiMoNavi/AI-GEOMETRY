import unittest

from angrid.geometry.queries.section_mating import match_section_contours


def rectangle(x, half_width, half_height, depth, face):
    xy = [(x - half_width, -half_height), (x + half_width, -half_height),
          (x + half_width, half_height), (x - half_width, half_height)]
    return {"contour_id": face, "nesting_depth": depth, "points_m": [[a, b, 0] for a, b in xy]}


class CompleteContourTests(unittest.TestCase):
    def test_coincident_centers_can_still_cross_the_socket_wall(self):
        moving = {"complete_for_section": True, "contours": [
            rectangle(-1, .15, .08, 0, 1), rectangle(1, .08, .15, 0, 2)]}
        fixed = {"complete_for_section": True, "contours": [
            rectangle(0, 2, .5, 0, 3), rectangle(1, .09, .16, 1, 4), rectangle(-1, .16, .09, 1, 5)]}
        result = match_section_contours(moving, fixed, .001, .005, 20)
        self.assertEqual(result["accepted_count"], 1)
        self.assertEqual(result["candidates"][0]["target_indices"], [1, 0])
        for row in result["candidates"][0]["pairs"]:
            self.assertAlmostEqual(row["clearance_m"], .01)
        self.assertEqual(match_section_contours(moving, fixed, .001, .011, 20)["accepted_count"], 0)
        fixed["contours"][2] = rectangle(-1, .14, .09, 1, 5)
        self.assertEqual(match_section_contours(moving, fixed, .001, 0, 20)["accepted_count"], 0)

    def test_incomplete_contour_or_search_cannot_certify_uniqueness(self):
        moving = {"complete_for_section": True, "contours": [
            rectangle(-1, .08, .08, 0, 1), rectangle(1, .08, .08, 0, 2)]}
        fixed = {"complete_for_section": True, "contours": [
            rectangle(0, 2, .5, 0, 0), rectangle(-1, .09, .09, 1, 1), rectangle(1, .09, .09, 1, 2)]}
        result = match_section_contours(moving, fixed, .001, 0, 1)
        self.assertFalse(result["candidates_complete"])
        self.assertEqual(match_section_contours(moving, fixed, .001, 0, 2)["accepted_count"], 2)
        fixed["complete_for_section"] = False
        self.assertEqual(match_section_contours(moving, fixed, .001, 0, 2)["stop_reason"], "incomplete_section")
