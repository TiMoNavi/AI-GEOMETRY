from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from angrid.application.session import Session
from angrid.persistence.records import replay
from angrid.core.errors import WorldError
from angrid.core.world import read_json


ROOT = Path(__file__).resolve().parents[1]
MODEL = ROOT / "competition" / "AI-Geometry-Models" / "GLTF" / "AI_Geometry_Input.glb"


class ModelHistoryTests(unittest.TestCase):
    def test_glb_import_instance_edit_history_capture_and_disk_archive(self):
        empty_world = read_json(ROOT / "examples" / "m1" / "empty.json")
        initial = {"record_format": 1, "branch": "main", "initial_world": empty_world, "steps": []}
        with TemporaryDirectory() as directory:
            database = Path(directory) / "workbench.sqlite3"
            session = Session.from_record(initial, db_path=database)
            imported = session.invoke(
                "import_model", {"source_path": str(MODEL), "voxel_size_m": 0.25, "part_ids": ["A002"]},
                expected_revision=0, call_id="import-a002",
            )
            self.assertEqual(imported["status"], "ok", imported)
            asset_ref = imported["result"]["asset_ref"]
            self.assertEqual(imported["result"]["import_report"]["part_count"], 1)
            self.assertEqual(imported["state"]["revision"], 1)

            created = session.invoke(
                "instantiate_geometry_asset",
                {"base_version": 0, "asset_ref": asset_ref, "entity_id": "cube-model",
                 "translation_m": [1.0, 2.0, 3.0]},
                expected_revision=1, call_id="instantiate-a002",
            )
            self.assertEqual(created["status"], "ok", created)
            self.assertEqual((session.world["format_version"], session.world["version"]), (2, 1))
            self.assertEqual(session.selection, ["cube-model"])
            self.assertEqual(replay(session.record)[0], session.world)

            state = session.invoke("state_read", {"step": 1})["result"]
            self.assertIn(asset_ref, state["geometry_assets"])
            self.assertEqual(state["world"]["entities"][0]["geometry_ref"], asset_ref)
            capture = session.invoke(
                "capture_view", {"step": 1, "views": ["front"], "width": 64, "height": 64}
            )
            self.assertEqual(capture["status"], "ok", capture)
            self.assertTrue(capture["result"]["images"][0]["data"])

            asset = state["geometry_assets"][asset_ref]
            bounds = asset["voxel_bounds_m"]
            point = [shift + (lo + hi) / 2 for shift, lo, hi in zip(
                state["world"]["entities"][0]["translation_m"], bounds["min"], bounds["max"])]
            measured = session.invoke(
                "query_scene_distance", {"step": 1, "point_m": point,
                                         "query_options": {"max_cells": 32}}
            )
            self.assertEqual(measured["status"], "ok", measured)
            self.assertEqual(measured["result"]["source_policy"], "voxel_only")
            self.assertEqual(measured["result"]["interval_m"], [0, 0])
            self.assertEqual(measured["result"]["evidence"]["witness_entity_id"], "cube-model")
            self.assertEqual(measured["result"]["evidence"]["witness_cell"]["part_id"], "A002")

            moved = session.invoke(
                "translate", {"base_version": 1, "ids": ["cube-model"], "unit": "m",
                              "delta": [0.5, 0.0, 0.0]},
                expected_revision=session.revision, call_id="move-a002",
            )
            self.assertEqual(moved["status"], "ok", moved)
            self.assertEqual(session.world["entities"][0]["translation_m"], [1.5, 2.0, 3.0])
            self.assertEqual(session.invoke("history_undo", {}, expected_revision=session.revision)["status"], "ok")
            self.assertEqual(session.world["entities"][0]["translation_m"], [1.0, 2.0, 3.0])
            self.assertEqual(session.invoke("history_redo", {}, expected_revision=session.revision)["status"], "ok")

            archive = deepcopy(session.record)
            self.assertIn(asset_ref, archive["geometry_assets"])
            self.assertIn(asset["source_blob_ref"], archive["geometry_blobs"])
            session.close()
            corrupted = {**archive, "geometry_assets": {}}
            with self.assertRaisesRegex(WorldError, "missing geometry asset"):
                Session.from_record(corrupted)
            corrupted = {**archive, "geometry_blobs": {}}
            with self.assertRaisesRegex(WorldError, "missing source blob"):
                Session.from_record(corrupted)

            reopened = Session.from_record(initial, db_path=database)
            self.assertEqual(reopened.world["entities"][0]["translation_m"], [1.5, 2.0, 3.0])
            self.assertEqual(reopened.invoke("state_read", {})["status"], "ok")
            reopened.close()

            offline = Session.from_record(archive, db_path=Path(directory) / "offline.sqlite3")
            self.assertEqual(replay(offline.record)[0], offline.world)
            restored = offline.invoke("state_read", {"step": 1})["result"]
            self.assertIn(asset_ref, restored["geometry_assets"])
            self.assertEqual(offline._store.get_geometry_blob(asset["source_blob_ref"]),
                             MODEL.read_bytes())
            offline.close()


if __name__ == "__main__":
    unittest.main()
