from copy import deepcopy
import unittest

import trimesh

from angrid.application.session import Session
from angrid.geometry.queries.geometry_sections import measure_triangle_mesh_section
from angrid.geometry.assets.voxel_assets import _asset_digest, validate_voxel_asset
from tests.test_geometry_point import import_mesh
from tests.test_geometry_relations import world_with_cubes


class VolumeEvidenceTests(unittest.TestCase):
    def setUp(self):
        box = trimesh.creation.box()
        box.faces[0] = box.faces[0, ::-1]
        self.asset, self.source, self.part_id = import_mesh(box, voxel_size_m=.2)
        self.session = Session(world_with_cubes([0, 0, 0], [3, 0, 0]))
        self.addCleanup(self.session.close)

    def place(self, asset):
        store = self.session._store
        store.put_geometry_blob(asset["source_blob_ref"], self.source)
        store.put_asset(asset["asset_ref"], asset)
        response = self.session.invoke("instantiate_geometry_asset", {
            "asset_ref": asset["asset_ref"], "entity_id": "mesh", "translation_m": [0, 0, 0],
            "base_version": self.session.world["version"],
        }, expected_revision=self.session.revision)
        self.assertEqual(response["status"], "ok", response)

    def read(self, tool, **args):
        response = self.session.invoke(tool, args)
        self.assertEqual(response["status"], "ok", response)
        return response["result"]

    def test_bad_winding_preserves_surface_but_never_certifies_material(self):
        self.place(self.asset)
        report = self.asset["import_report"]
        self.assertEqual((report["solid_part_count"], report["surface_only_part_count"]), (0, 1))
        point = [.5, .5, .5]
        scene = self.read("query_scene_distance", point_m=point)
        pair = self.read("query_entity_relation", entity_a_id="mesh", entity_b_id="b")
        self.assertEqual(scene["source_volume_classification"], "unknown_volume")
        self.assertEqual(pair["source_volume_classification"], "unknown_volume")
        part = self.read("query_point_to_part", entity_id="mesh", part_id=self.part_id, point_m=point)
        self.assertEqual(part["point_classification"], "undetermined")
        self.assertEqual(part["stop_reason"], "inconsistent_winding")
        self.assertEqual(part["unsigned_distance_m"], .5)
        self.assertIsNone(part["signed_distance_m"])
        surface = self.read("query_point_to_part", entity_id="mesh", part_id=self.part_id, point_m=[0, .5, .5])
        self.assertEqual(surface["point_classification"], "surface")
        self.assertEqual(surface["unsigned_distance_m"], 0)
        section = self.read("geometry-measure-section", entity_id="mesh", part_id=self.part_id,
                            plane_point_m=point, plane_normal=[0, 0, 1])
        self.assertTrue(section["closed_mesh"])
        self.assertEqual(section["stop_reason"], "unknown_volume")
        self.assertIsNone(section["section_area_m2"])
        self.assertTrue(section["contours"])

    def test_historical_report_is_corrected_separately_from_its_content_address(self):
        legacy = deepcopy(self.asset)
        legacy["import_report"].update(solid_part_count=1, surface_only_part_count=0)
        legacy["asset_ref"] = _asset_digest(legacy)
        self.place(legacy)
        ref = legacy["asset_ref"]
        response = self.session.invoke("read_geometry_asset", {"asset_ref": ref})
        self.assertEqual(validate_voxel_asset(response["result"]), legacy)
        self.assertEqual(response["effective_import_report"], self.asset["import_report"])
        current = self.read("list_geometry_parts", asset_ref=ref)
        self.assertEqual(current["import_report"], self.asset["import_report"])
        self.assertEqual(current["parts"][0]["source_volume_classification"], "unknown_volume")
        state = self.read("state_read")
        archive = self.read("history_read", include_record=True)
        for snapshot in (state, archive):
            self.assertEqual(snapshot["effective_import_reports"][ref], self.asset["import_report"])
        self.assertEqual(archive["record"]["geometry_assets"][ref], legacy)

    def test_direct_section_checks_topology_when_only_edge_closure_is_known(self):
        mesh = trimesh.creation.box()
        mesh.faces[0] = mesh.faces[0, ::-1]
        result = measure_triangle_mesh_section(
            mesh.triangles.tolist(), list(range(len(mesh.faces))), [0, 0, 0], [0, 0, 1],
            source_complete=True, closed_mesh=mesh.is_watertight,
        )
        self.assertEqual(result["stop_reason"], "unknown_volume")
        self.assertIsNone(result["section_area_m2"])
        self.assertEqual(len(result["contours"]), 1)

    def test_legacy_fill_without_topology_certification_is_unverified(self):
        legacy = deepcopy(self.asset)
        part = legacy["parts"][0]
        del part["solid_topology"]
        part["occupancy_semantics"] = "solid_volume"
        legacy["import_report"].update(solid_part_count=1, surface_only_part_count=0)
        legacy["asset_ref"] = _asset_digest(legacy)
        self.place(legacy)
        summary = self.read("list_geometry_parts", asset_ref=legacy["asset_ref"])
        self.assertEqual(summary["import_report"]["unverified_part_count"], 1)
        self.assertEqual(summary["import_report"]["solid_part_count"], 0)
        self.assertEqual(self.read("query_scene_distance", point_m=[9, 9, 9])["source_volume_classification"],
                         "unknown_volume")
        point = self.read("query_point_to_part", entity_id="mesh", part_id=self.part_id, point_m=[.5, .5, .5])
        self.assertEqual(point["point_classification"], "undetermined")
        self.assertEqual(point["stop_reason"], "inconsistent_winding")
        self.assertIsNone(point["signed_distance_m"])
