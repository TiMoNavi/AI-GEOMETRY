import unittest

import trimesh

from angrid.application.session import Session
from angrid.core.world import read_json
from tests.test_geometry_projection_tool import EMPTY, import_mesh


class BatchSectionTests(unittest.TestCase):
    def setUp(self):
        self.session = Session(read_json(EMPTY))
        self.addCleanup(self.session.close)

    def call(self, name, **args):
        reply = self.session.invoke(name, args, expected_revision=self.session.revision)
        self.assertEqual(reply["status"], "ok", reply.get("error"))
        return reply["result"]

    def test_rotated_negative_axis_matches_each_public_single_plane(self):
        _, asset = import_mesh(self.session, trimesh.creation.icosphere(subdivisions=2))
        self.call("geometry-rotate", base_version=1, ids=["measured"], axis="y", angle_deg=90,
                  pivot_m=[4, -2, 1])
        shape = dict(entity_id="measured", part_id=asset["parts"][0]["part_id"])
        high = self.call("query_entity_bounds", **shape)["source_geometry_bounds_world_m"]["max"][0]
        plane = dict(**shape, plane_normal=[-3, 0, 0])
        anchor = [high, 1e16, -1e16]
        result = self.call("geometry-find-section", **plane, plane_point_m=anchor,
                           offset_range_m=[.02, .90], target_area_m2=1.5, area_tolerance_m2=1e-5)
        self.assertEqual(result["search_status"], "found")
        self.assertGreater(len(result["samples"]), 3)
        self.assertEqual(result["geometry_reads"]["source_scene_decodes"], 1)
        section = result["section"]
        self.assertEqual(section["search_method"], "axis_face_ranges")
        self.assertEqual(section["visited_nodes"], 0)
        # A far tangential anchor, placement and orientation must affect both paths identically.
        for sample in result["samples"]:
            point = [high - sample["offset_m"], *anchor[1:]]
            measured = self.call("geometry-measure-section", **plane, plane_point_m=point)
            self.assertEqual(measured["search_method"], "octree")
            self.assertEqual(sample["area_m2"], measured["section_area_m2"])
            self.assertEqual(sample["section_status"], measured["stop_reason"])
            if sample["offset_m"] == result["offset_m"]:
                for key in ("contours", "segments", "intersected_face_ids", "coplanar_face_ids",
                            "touch_points_m", "complete_for_section"):
                    self.assertEqual(section[key], measured[key], key)

    def test_coplanar_interior_sample_preserves_undetermined_and_face_evidence(self):
        sphere = trimesh.creation.icosphere(subdivisions=1)
        box = trimesh.creation.box(extents=[.5, .5, .5])
        # glTF Y maps to the asset's vertical axis. The box's top is 0.5 m above the sphere's bottom.
        box.apply_translation([3, -.75, 0])
        _, asset = import_mesh(self.session, trimesh.util.concatenate([sphere, box]))
        part = asset["parts"][0]
        bottom = part["bounds_m"]["min"][2]
        args = dict(entity_id="measured", part_id=part["part_id"],
                    coordinate_space="asset_local", plane_normal=[0, 0, 1])
        result = self.call("geometry-find-section", **args, plane_point_m=[0, 0, bottom],
                           offset_range_m=[-.125, 1.125], target_area_m2=1.)
        self.assertEqual([s["offset_m"] for s in result["samples"]], [-.125, 1.125, .5])
        self.assertEqual(result["search_status"], "undetermined")
        self.assertEqual(result["stop_reason"], "section_undetermined")
        section = result["section"]
        self.assertEqual(section["search_method"], "axis_face_ranges")
        self.assertEqual(section["stop_reason"], "plane_coplanar_with_surface")
        self.assertIsNone(section["section_area_m2"])
        self.assertTrue(section["coplanar_face_ids"])
        single = self.call("geometry-measure-section", **args, plane_point_m=[0, 0, bottom + .5])
        for field in ("intersected_face_ids", "coplanar_face_ids", "segments", "touch_points_m"):
            self.assertEqual(section[field], single[field], field)

    def test_terminal_endpoint_budget_and_oblique_search_keep_the_octree_path(self):
        _, asset = import_mesh(self.session, trimesh.creation.icosphere(subdivisions=1))
        part = asset["parts"][0]
        bounds = part["bounds_m"]
        center = [(lo + hi) / 2 for lo, hi in zip(bounds["min"], bounds["max"])]
        args = dict(entity_id="measured", part_id=part["part_id"], coordinate_space="asset_local")
        axis = dict(**args, plane_normal=[0, 0, 1], plane_point_m=[0, 0, bounds["min"][2]])
        endpoint = self.call("geometry-find-section", **axis, offset_range_m=[-.1, .9], target_area_m2=0)
        self.assertEqual(len(endpoint["samples"]), 1)
        self.assertEqual(endpoint["section"]["search_method"], "octree")
        budget = self.call("geometry-find-section", **axis, offset_range_m=[.2, .9],
                           target_area_m2=1., triangle_budget=1)
        self.assertEqual(budget["section"]["search_method"], "octree")
        self.assertEqual(budget["section"]["stop_reason"], "triangle_budget_reached")
        self.assertIsNone(budget["section"]["section_area_m2"])
        oblique = self.call("geometry-find-section", **args, plane_normal=[1, 0, 1],
                            plane_point_m=center, offset_range_m=[-1.1, 0], target_area_m2=.7)
        self.assertEqual(oblique["search_status"], "found")
        self.assertGreater(len(oblique["samples"]), 2)
        self.assertEqual(oblique["section"]["search_method"], "octree")
