from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from angrid.application.session import Session
from angrid.geometry.assets.voxel_assets import read_octree_node
from angrid.core.world import read_json


EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "m1"


class RegionTests(unittest.TestCase):
    def test_cube_bounds_focus_conflicts_and_snapshot_identity(self):
        session = Session(read_json(EXAMPLES / "offset.json"))
        self.addCleanup(session.close)
        addr = {"branch": "main", "step": 0, "entity_id": "offset-cube"}
        seen = session.invoke("resolve_region", addr)
        target = seen["result"]
        self.assertEqual(target["local_bounds_m"], {"min": [.5, -.25, .75], "max": [.75, 0, 1]})
        self.assertEqual(target["world_bounds_m"], {"min": [.625, -.75, 1.75], "max": [.875, -.5, 2]})
        bounds = session.invoke("query_entity_bounds", addr)["result"]
        for frame in ("local", "world"):
            for representation in ("source_geometry", "occupied_representation"):
                self.assertEqual(bounds[f"{representation}_bounds_{frame}_m"], target[f"{frame}_bounds_m"])
        self.assertIsNone(seen["state"]["region_focus"])
        write = {"call_id": "pick", "expected_revision": 0}
        published = session.invoke("set_region_focus", addr, **write)
        self.assertEqual(published["result"], {"focus": target, "is_current": True, "matches_snapshot": True})
        self.assertEqual(published["state"]["region_focus"], target)
        self.assertEqual((session.head, session.world["version"], session.selection), (0, 0, []))
        self.assertEqual(session.invoke("set_region_focus", addr, **write), published)
        failure = session.invoke("set_region_focus", {**addr, "part_id": "p"}, expected_revision=1)
        self.assertEqual((failure["status"], failure["state"]["region_focus"], session.revision), ("failed", target, 1))
        conflict = session.invoke("set_region_focus", {"clear": True, "branch": "main", "step": 0}, expected_revision=0)
        self.assertEqual(conflict["error_code"], "revision_conflict")
        session.invoke("translate", {"base_version": 0, "ids": ["offset-cube"], "delta": [2, 0, 0], "unit": "m"},
                       expected_revision=1)
        self.assertEqual(session.invoke("read_region_focus", {})["result"],
                         {"focus": target, "is_current": False, "matches_snapshot": False})
        self.assertTrue(session.invoke("read_region_focus", {"branch": "main", "step": 0})["result"]["matches_snapshot"])
        current = session.invoke("resolve_region", {**addr, "step": 1})["result"]
        self.assertEqual(current["world_bounds_m"]["min"][0], target["world_bounds_m"]["min"][0] + 2)
        published = session.invoke("set_region_focus", {**addr, "step": 1}, expected_revision=session.revision)
        session.invoke("history_undo", {}, expected_revision=session.revision)
        session.invoke("translate", {"base_version": 0, "ids": ["offset-cube"], "delta": [-2, 0, 0], "unit": "m"},
                       expected_revision=session.revision)
        self.assertNotEqual(session.branch, "main")
        self.assertEqual(session.head, 1)
        self.assertFalse(session.invoke("read_region_focus", {})["result"]["matches_snapshot"])
        self.assertEqual(session.invoke("read_region_focus", {})["result"]["focus"], published["result"]["focus"])
        cleared = session.invoke("set_region_focus", {"branch": session.branch, "step": 1, "clear": True},
                                 expected_revision=session.revision)
        self.assertIsNone(cleared["state"]["region_focus"])

    def test_disk_address_lookup_and_lazy_migration(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "region.sqlite3"
            initial = read_json(EXAMPLES / "empty.json")
            session = Session(initial, db_path=path)
            try:
                imported = session.invoke("import_model", {"source_path": "GLTF/AI_Geometry_Input.glb",
                    "part_ids": ["A002"], "voxel_size_m": .25}, expected_revision=0)
                ref = imported["result"]["asset_ref"]
                session.invoke("instantiate_geometry_asset", {"base_version": 0, "asset_ref": ref,
                               "translation_m": [1.25, -2, 3], "entity_id": "piece"}, expected_revision=session.revision)
                manifest = session.invoke("read_geometry_asset", {"asset_ref": ref})["result"]
                addr = {"entity_id": "piece", "branch": "main", "step": 1}
                tree = manifest["parts"][0]["octree"]
                interior = next(n for n in tree["nodes"] if n.get("state") == "solid" and n["depth"] < tree["max_depth"])
                deep = {"depth": interior["depth"] + 1, "morton": 8 * interior["morton"] + 4}
                part = {"part_id": "A002"}
                reference = read_octree_node(manifest, "A002", **deep)
                with patch.object(session._store, "get_asset", side_effect=AssertionError("loaded full manifest")):
                    whole = session.invoke("resolve_region", addr)["result"]
                    self.assertEqual(whole["parts"][0]["max_depth"], tree["max_depth"])
                    root = session.invoke("resolve_region", {**addr, **part})["result"]
                    self.assertEqual(len(root["children"]), 8)
                    for axis, shift in enumerate([1.25, -2, 3]):
                        self.assertEqual(root["world_bounds_m"]["min"][axis], tree["origin_m"][axis] + shift)
                    focus = session.invoke("set_region_focus", {**addr, **part, **deep},
                                           expected_revision=session.revision)["result"]["focus"]
                    self.assertEqual(focus["node"], reference["node"])
                    self.assertEqual((focus["depth"], focus["morton"]), (interior["depth"], interior["morton"]))
                    self.assertEqual(focus["children"], [])
                    self.assertEqual(session.invoke("read_geometry_asset", {
                        "asset_ref": ref, **part, **deep})["result"], reference)
                    bad = session.invoke("resolve_region", {**addr, **part, "depth": tree["max_depth"] + 1})
                    self.assertEqual(bad["status"], "failed")
            finally:
                session.close()

            # Reproduce a pre-index database. Its source, manifests, instances and
            # history are kept verbatim. Cached indices should rebuild exactly once.
            db = sqlite3.connect(path)
            try:
                db.execute("DROP TABLE octree_surface_refs")
                db.execute("DROP TABLE octree_nodes")
                db.execute("DROP TABLE octree_parts")
                db.commit()
            finally:
                db.close()
            reopened = Session(initial, db_path=path)
            try:
                self.assertEqual(reopened.invoke("read_region_focus", {})["result"]["focus"], focus)
                self.assertEqual(reopened._store.read_octree_node(ref, "A002", **deep), reference)
                with patch.object(reopened._store, "get_asset", side_effect=AssertionError("rebuilt index twice")):
                    self.assertEqual(reopened._store.read_octree_node(ref, "A002", **deep), reference)
            finally:
                reopened.close()
