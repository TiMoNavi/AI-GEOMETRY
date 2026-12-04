from pathlib import Path
import unittest
from unittest.mock import patch

import angrid.geometry.queries.geometry_inspection as geometry_inspection
from angrid.geometry.queries.geometry_inspection import list_geometry_parts, query_entity_bounds
from angrid.application.session import Session
from angrid.geometry.assets.voxel_assets import _asset_digest
from angrid.core.errors import WorldError
from angrid.core.world import load_world, read_json


ROOT = Path(__file__).resolve().parents[1]
EMPTY = ROOT / "examples" / "m1" / "empty.json"
MODEL = ROOT / "competition" / "AI-Geometry-Models" / "GLTF" / "AI_Geometry_Input.glb"


class GeometryInspectionTests(unittest.TestCase):
    def test_location_envelope_uses_snapshot_pose_and_only_index_headers(self):
        session = Session(read_json(EMPTY))
        self.addCleanup(session.close)

        def call(name, **args):
            result = session.invoke(name, args, expected_revision=session.revision)
            self.assertEqual(result["status"], "ok", result)
            return result["result"]

        asset = call("geometry-create-plate", width_m=2, depth_m=1, thickness_m=.2, voxel_size_m=.1)
        call("instantiate_geometry_asset", asset_ref=asset["asset_ref"], entity_id="plate",
             translation_m=[1, 2, 3], base_version=0)
        call("geometry-rotate", ids=["plate"], pivot_m=[1, 2, 3], axis="z", angle_deg=45, base_version=1)
        with patch.object(session._store, "get_asset", side_effect=AssertionError("manifest read")), \
             patch.object(session._store, "_ensure_octree_index", side_effect=AssertionError("index build")):
            before = call("geometry-locate-bounds", entity_id="plate", part_id="plate", branch="main", step=1)
            after = call("geometry-locate-bounds", entity_id="plate", part_id="plate",
                         compare_to={"branch": "main", "step": 1})
            comparison = after["comparison_snapshot"]
            self.assertTrue(comparison["same_local_geometry"])
            self.assertFalse(comparison["same_world_pose"])
            self.assertEqual(comparison["rotation_axes"], before["rotation_axes"])
            missing = call("geometry-locate-bounds", entity_id="plate", compare_to={"branch": "main", "step": 0})
            self.assertFalse(missing["comparison_snapshot"]["exists"])
            self.assertEqual(before["local_bounds_m"], after["local_bounds_m"])
            self.assertEqual(before["world_bounds_m"], {"min": [1, 2, 3], "max": [3, 3, 3.2]})
            self.assertAlmostEqual(after["world_bounds_m"]["min"][0], 1 - 2**-.5)
            self.assertAlmostEqual(after["world_bounds_m"]["max"][1], 2 + 3 * 2**-.5)
            self.assertEqual(after["selection"]["part_id"], "plate")
            for metric in ("indexed_node_lookups", "manifest_node_records_loaded", "indexed_surface_face_reads",
                           "source_blob_reads"):
                self.assertEqual(after["geometry_reads"][metric], 0)
            invalid = session.invoke("geometry-locate-bounds", {"entity_id": "plate", "part_id": "absent"})
            self.assertEqual(invalid["status"], "failed")
            # Simulate a document predating indexed parts, without altering the immutable asset.
            session._store.db.execute("CREATE TEMP TABLE octree_parts (id INTEGER, asset_ref TEXT, part_id TEXT, tree TEXT)")
            legacy = call("geometry-locate-bounds", entity_id="plate", part_id="plate")
            self.assertEqual(legacy["local_bounds_m"], before["local_bounds_m"])
            self.assertEqual(legacy["geometry_basis"], "legacy_entity_envelope")
            self.assertIsNone(legacy["selection"])
            self.assertIsNone(legacy["part_id"])

    def test_v1_cube_bounds_are_exact_and_report_local_and_world_frames(self):
        world = load_world(EMPTY)
        world["cell_size_m"] = .25
        world["entities"] = [{
            "id": "cube", "geometry_version": 0, "local_cell": [1, 2, 3],
            "translation_m": [.1, -.2, .3],
        }]

        result = query_entity_bounds(world, "cube")

        self.assertEqual(result["geometry_basis"], "exact_v1_cube")
        self.assertEqual(result["source_geometry_bounds_local_m"], {
            "min": [.25, .5, .75], "max": [.5, .75, 1],
        })
        expected_world = {"min": [.35, .3, 1.05], "max": [.6, .55, 1.3]}
        for key in ("source_geometry_bounds_world_m", "occupied_representation_bounds_world_m"):
            for endpoint in ("min", "max"):
                for actual, expected in zip(result[key][endpoint], expected_world[endpoint]):
                    self.assertAlmostEqual(actual, expected)

    def test_imported_part_inventory_and_bounds_keep_surface_and_occupied_bounds_distinct(self):
        session = Session(read_json(EMPTY))
        self.addCleanup(session.close)
        imported = session.invoke("import_model", {
            "source_path": str(MODEL), "voxel_size_m": .25, "part_ids": ["A002", "B001"],
            "projection_grids": [{"part_id": "A002", "axis": "z", "kind": "lower_support", "pitch_m": .25}],
        }, expected_revision=0)
        self.assertEqual(imported["status"], "ok", imported)
        asset_ref = imported["result"]["asset_ref"]
        asset = session._store.get_asset(asset_ref)

        inventory = list_geometry_parts(asset)
        self.assertEqual(inventory["part_count"], 2)
        self.assertEqual((inventory["offset"], inventory["next_offset"]), (0, None))
        self.assertEqual([part["part_id"] for part in inventory["parts"]], ["A002", "B001"])
        def first_page():
            response = session.invoke("list_geometry_parts", {"asset_ref": asset_ref, "limit": 1})
            self.assertEqual(response["status"], "ok", response)
            return response["result"]

        page = first_page()
        self.assertEqual(page["parts"], inventory["parts"][:1])
        self.assertEqual(page["parts"][0]["projection_grids"], [{"axis": "z", "kind": "lower_support", "pitch_m": .25}])
        session._store.db.execute("UPDATE octree_query_parts SET metadata=json_remove(metadata,'$.inventory.projection_grids')")
        with patch.object(session._store, "get_asset", side_effect=AssertionError("manifest read")):
            self.assertEqual(first_page()["parts"], page["parts"])
        self.assertEqual(page["geometry_reads"]["manifest_node_records_loaded"], 0)
        session._store.db.execute("UPDATE octree_query_assets SET metadata=json_remove(metadata, '$.inventory')")
        self.assertGreater(first_page()["geometry_reads"]["manifest_node_records_loaded"], 0)
        self.assertEqual(first_page()["geometry_reads"]["manifest_node_records_loaded"], 0)
        for part in inventory["parts"]:
            self.assertEqual(part["voxel_size_m"], .25)
            self.assertGreater(part["triangle_count"], 0)
            self.assertGreater(part["occupied_voxel_count"], 0)
            self.assertIsNotNone(part["source_geometry_bounds_m"])
            self.assertIsNotNone(part["occupied_representation_bounds_m"])
            self.assertEqual(part["surface_evidence"]["representation"], "source_triangle_candidates")

        with patch("angrid.geometry.queries.geometry_inspection._part_occupied_bounds",
                   wraps=geometry_inspection._part_occupied_bounds) as occupied_bounds:
            first_page = list_geometry_parts(asset, offset=0, limit=1)
            self.assertEqual((first_page["part_count"], first_page["offset"],
                              first_page["next_offset"]), (2, 0, 1))
            self.assertEqual([part["part_id"] for part in first_page["parts"]], ["A002"])
            self.assertEqual([call.args[0]["part_id"] for call in occupied_bounds.call_args_list], ["A002"])

        second_page = list_geometry_parts(asset, offset=1, limit=1)
        self.assertEqual((second_page["part_count"], second_page["offset"],
                          second_page["next_offset"]), (2, 1, None))
        self.assertEqual([part["part_id"] for part in second_page["parts"]], ["B001"])

        translation = [.4, -.3, 1.2]
        instantiated = session.invoke("instantiate_geometry_asset", {
            "base_version": 0, "asset_ref": asset_ref, "entity_id": "assembly",
            "translation_m": translation,
        }, expected_revision=session.revision)
        self.assertEqual(instantiated["status"], "ok", instantiated)
        result = query_entity_bounds(session.world, "assembly", part_id="A002",
                                     geometry_assets={asset_ref: asset})
        part = next(item for item in inventory["parts"] if item["part_id"] == "A002")
        self.assertEqual(result["source_geometry_bounds_local_m"], part["source_geometry_bounds_m"])
        self.assertEqual(result["occupied_representation_bounds_local_m"],
                         part["occupied_representation_bounds_m"])
        for frame_key, local_key in (
                ("source_geometry_bounds_world_m", "source_geometry_bounds_m"),
                ("occupied_representation_bounds_world_m", "occupied_representation_bounds_m")):
            for endpoint in ("min", "max"):
                for actual, local, offset in zip(result[frame_key][endpoint], part[local_key][endpoint], translation):
                    self.assertAlmostEqual(actual, local + offset)

    def test_entity_bounds_for_legacy_fixed_resolution_asset(self):
        from angrid.importers import import_model

        asset, _ = import_model(str(MODEL), voxel_size_m=.25, part_ids=["A002"])
        del asset["finest_cell_size_m"]
        del asset["parts"][0]["octree"]["finest_cell_size_m"]
        ref = asset["asset_ref"] = _asset_digest(asset)
        world = load_world(EMPTY)
        world.update(format_version=2, entities=[{
            "id": "legacy", "geometry_version": 0, "local_cell": [0, 0, 0],
            "translation_m": [0, 0, 0], "geometry_ref": ref,
            "local_bounds_m": asset["voxel_bounds_m"],
        }])
        bounds = query_entity_bounds(world, "legacy", geometry_assets={ref: asset})
        self.assertEqual(bounds["voxel_size_m"], .25)
        self.assertEqual(bounds["source_geometry_bounds_world_m"], asset["bounds_m"])

    def test_unknown_entity_asset_and_part_are_reported(self):
        world = load_world(EMPTY)
        with self.assertRaisesRegex(WorldError, "unknown entity_id"):
            query_entity_bounds(world, "missing")
        world["format_version"] = 2
        world["entities"] = [{
            "id": "broken", "geometry_version": 0, "local_cell": [0, 0, 0],
            "translation_m": [0, 0, 0], "geometry_ref": "sha256:" + "0" * 64,
            "local_bounds_m": {"min": [0, 0, 0], "max": [1, 1, 1]},
        }]
        with self.assertRaisesRegex(WorldError, "missing geometry asset"):
            query_entity_bounds(world, "broken", geometry_assets={})

        session = Session(read_json(EMPTY))
        self.addCleanup(session.close)
        imported = session.invoke("import_model", {
            "source_path": str(MODEL), "voxel_size_m": .25, "part_ids": ["A002"],
        }, expected_revision=0)
        asset_ref = imported["result"]["asset_ref"]
        session.invoke("instantiate_geometry_asset", {
            "base_version": 0, "asset_ref": asset_ref, "entity_id": "assembly",
            "translation_m": [0, 0, 0],
        }, expected_revision=session.revision)
        with self.assertRaisesRegex(WorldError, "unknown geometry part_id"):
            query_entity_bounds(session.world, "assembly", part_id="missing",
                                 geometry_assets={asset_ref: session._store.get_asset(asset_ref)})


if __name__ == "__main__":
    unittest.main()
