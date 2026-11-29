from contextlib import closing
from hashlib import sha256
from pathlib import Path
import unittest
from uuid import uuid4

import trimesh

from angrid.agent.verified_exports import export_verified_glbs, verified_export_path
from angrid.application.documents import Documents
from angrid.application.session import Session
from angrid.core.world import read_json


class VerifiedExportTests(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1] / "examples/m1/three_steps.json"
        self.documents = self.enterContext(closing(Documents(Session.from_record(read_json(path)), None)))
        self.run_id = uuid4().hex

    def export(self, requests, **options):
        return export_verified_glbs(self.documents, "default", self.run_id, requests, **options)

    def test_reopens_selected_snapshots_with_distinct_world_geometry(self):
        target = {"branch": "main", "surface": "exact", "entity_ids": ["cube-0-0-2"]}
        before, after, whole = self.export([
            {**target, "filename": "初始.glb", "step": 1},
            {**target, "filename": "移动后.glb", "step": 3},
            {"branch": "main", "step": 3, "surface": "exact", "filename": "场景.glb"},
        ])
        for a in (before, after, whole):
            path = verified_export_path(self.documents, "default", self.run_id, a["filename"])
            self.assertEqual(a["sha256"], sha256(path.read_bytes()).hexdigest())
            self.assertEqual(a["byte_length"], path.stat().st_size)
            self.assertEqual(len(trimesh.load_scene(path).graph.nodes_geometry), a["mesh_count"])
            self.assertTrue(all(m["watertight"] for m in a["meshes"]))
        self.assertEqual((before["step"], after["step"]), (1, 3))
        self.assertNotEqual(before["sha256"], after["sha256"])
        self.assertEqual(before["meshes"][0]["world_bounds_m"], [[0., 0., .5], [.25, .25, .75]])
        self.assertEqual(after["meshes"][0]["world_bounds_m"], [[0., 0., 1.], [.25, .25, 1.25]])
        self.assertEqual((whole["mesh_count"], whole["triangle_count"]), (27, 324))
        with self.assertRaisesRegex(ValueError, "已经保存"):
            self.export([{**target, "filename": before["filename"], "step": 3}])

    def test_requires_authorized_document_for_forked_snapshots(self):
        with self.documents.use("default") as session:
            fork = self.documents.workspace_tool("default", session, "branch_project",
                {"name": "另一副本", "step": 1}, uuid4().hex, "branch-test")["document"]["id"]
        request = {"document_id": fork, "branch": "main", "step": 1, "surface": "exact", "filename": "副本.glb"}
        with self.assertRaisesRegex(ValueError, "本次解题"):
            self.export([request])
        result, = self.export([request], allowed_document_ids={fork})
        self.assertEqual((result["document_id"], result["step"]), (fork, 1))
        self.assertIn("/default/verified-exports/", result["download_url"])

    def test_empty_snapshot_discards_batch_and_allows_retry(self):
        request = {"filename": "complete.glb", "branch": "main", "step": 3, "surface": "exact"}
        with self.assertRaisesRegex(ValueError, "empty.glb"):
            self.export([request, {**request, "filename": "empty.glb", "step": 0}])
        with self.assertRaises(FileNotFoundError):
            verified_export_path(self.documents, "default", self.run_id, request["filename"])
        self.assertEqual(len(self.export([request])), 1)

    def test_default_surface_reopens_indexed_part_of_imported_model(self):
        with self.documents.use("default") as session:
            imported = session.invoke("import_model", {
                "source_path": "GLTF/AI_Geometry_Input.glb", "part_ids": ["A002", "B002"], "voxel_size_m": .5,
            }, expected_revision=session.revision)
            self.assertEqual(imported["status"], "ok", imported.get("error"))
            placed = session.invoke("instantiate_geometry_asset", {
                "base_version": session.world["version"], "asset_ref": imported["result"]["asset_ref"],
                "entity_id": "object", "translation_m": [1, 2, 3],
            }, expected_revision=session.revision)
            self.assertEqual(placed["status"], "ok", placed.get("error"))
        result, = self.export([{"filename": "part.glb", "branch": "main", "step": placed["state"]["head"],
                               "entity_ids": ["object"], "part_ids": ["A002"]}])
        self.assertEqual((result["surface"], result["mesh_count"], result["triangle_count"]), ("indexed", 1, 12))
        self.assertEqual(result["meshes"][0]["node"], "A002")

    def test_invalid_download_and_duplicate_filenames(self):
        request = {"filename": "模型.glb", "branch": "main", "step": 1}
        with self.assertRaisesRegex(ValueError, "不能重复"):
            self.export([request, {**request, "filename": "模型.GLB"}])
        for name in ("../model.glb", "NUL.glb", "data.glb:stream.glb", "sub\\model.glb"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                verified_export_path(self.documents, "default", self.run_id, name)
        with self.assertRaises(ValueError):
            verified_export_path(self.documents, "default", "..", "模型.glb")
