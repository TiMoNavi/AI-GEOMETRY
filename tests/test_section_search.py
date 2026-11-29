from contextlib import closing
from pathlib import Path
import unittest
from unittest.mock import patch

from angrid.application.session import Session
from angrid.geometry.queries.section_search import find_section
from angrid.geometry.assets.source_mesh import load_source_part_mesh
from angrid.core.world import read_json


class SectionSearchTests(unittest.TestCase):
    def test_official_mesh_search_shares_one_decode_and_returns_the_measured_contour(self):
        root = Path(__file__).resolve().parents[1]
        with closing(Session(read_json(root / "examples/m1/empty.json"))) as session:
            def call(name, **args):
                reply = session.invoke(name, args, expected_revision=session.revision)
                self.assertEqual(reply["status"], "ok", reply.get("error"))
                return reply["result"]

            asset = call("import_model", source_path="GLTF/AI_Geometry_Input.glb", part_ids=["A001"],
                         voxel_size_m=.25)
            call("instantiate_geometry_asset", base_version=0, asset_ref=asset["asset_ref"],
                 entity_id="mesh", translation_m=[0, 0, 3])
            low = asset["parts"][0]["bounds_m"]["min"][2] + 3
            with patch("angrid.geometry.assets.source_mesh.load_source_part_mesh", wraps=load_source_part_mesh) as load:
                result = call("geometry-find-section", entity_id="mesh", part_id="A001",
                              plane_point_m=[0, 0, low], plane_normal=[0, 0, 2], offset_range_m=[0, 1],
                              target_area_m2=1)
            self.assertEqual(load.call_count, 1)
            self.assertEqual(result["search_status"], "found")
            self.assertAlmostEqual(result["offset_m"], .17468, places=5)
            self.assertLessEqual(abs(result["section"]["section_area_m2"] - 1), result["area_tolerance_m2"])
            self.assertTrue(result["section"]["contours"][0]["closed"])

    def test_area_jump_and_same_side_endpoints_do_not_certify_a_solution(self):
        def search(area, iterations=12):
            def measure(point):
                return {"section_area_m2": area(point[2]), "stop_reason": "synthetic_section"}

            return find_section(measure, [0, 0, 0], [0, 0, 1], [0, 1], 1, 1e-6, iterations)

        for area, reason in ((lambda z: 2.0 if z > .4 else 0, "iteration_budget_reached"),
                             (lambda z: 8 * z * (1 - z), "target_not_bracketed"),
                             (lambda z: None, "section_undetermined")):
            result = search(area)
            self.assertEqual(result["search_status"], "undetermined")
            self.assertIsNone(result["offset_m"])
            self.assertEqual(result["stop_reason"], reason)
        self.assertEqual(search(lambda z: 2 - 2 * z)["offset_m"], .5)
