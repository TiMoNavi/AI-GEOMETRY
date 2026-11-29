from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock
import unittest
from unittest.mock import patch

import numpy as np
import trimesh

from angrid.core.errors import SurfaceIndexUnavailable, WorldError
from angrid.core.geometry_reads import current_geometry_reads, geometry_read_scope
from angrid.geometry.assets.source_mesh import load_source_part_mesh
from angrid.geometry.io.glb_voxelization import voxelize_glb
from angrid.persistence.document_format import validate_surface_face_indexes
from angrid.persistence.store import BranchStore


class SurfaceFaceIndexTests(unittest.TestCase):
    def setUp(self):
        scene = trimesh.Scene()
        pose = trimesh.transformations.rotation_matrix(.37, [0, 1, 0])
        pose[:3, 3] = [-5.23, 1.21, 4.03]
        scene.add_geometry(trimesh.creation.box(), node_name="first", transform=pose)
        scene.add_geometry(trimesh.creation.box(), node_name="second")
        self.blob = scene.export(file_type="glb")
        faces = {}
        self.asset = voxelize_glb(self.blob, .5, surface_faces=faces)
        self.ref = self.asset["asset_ref"]
        self.blob_ref = self.asset["source_blob_ref"]
        self.store = BranchStore()
        self.addCleanup(self.store.close)
        self.store.put_geometry_blob(self.blob_ref, self.blob)
        with patch.object(self.store, "surface_bytes", side_effect=AssertionError("duplicate source read")):
            self.store.put_asset(self.ref, self.asset, surface_faces=faces)
        mesh = load_source_part_mesh(self.blob, self.asset, self.asset["parts"][0])
        self.expected = mesh.vertices[mesh.faces]

    def test_local_faces_preserve_order_and_physical_read_counts(self):
        a = self.store.indexed_asset(self.ref, RLock(), part_ids=["first"])
        with geometry_read_scope(), patch.object(self.store, "get_geometry_blob", side_effect=AssertionError):
            np.testing.assert_array_equal(a.read_surface_faces("first", [7, 1, 7]), self.expected[[7, 1, 7]])
            g = current_geometry_reads.get()
            self.assertEqual((g.indexed_surface_face_reads, g.indexed_surface_face_bytes), (2, 144))
            self.assertEqual(g.source_scene_decodes, 0)
            self.assertEqual(a.read_surface_faces("first", []).shape, (0, 3, 3))
            np.testing.assert_array_equal(a.read_surface_faces("first"), self.expected)
            for arg in ([True], [-1], [12], [1.0]):
                with self.subTest(arg=arg), self.assertRaises(WorldError):
                    a.read_surface_faces("first", arg)
            with self.assertRaises(WorldError):
                a.read_surface_faces("second")

    def test_portable_backup_and_old_project_recovery(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.angrid"
            self.store.backup_to(path)
            with closing(BranchStore(path)) as copy:
                validate_surface_face_indexes(copy)
                np.testing.assert_array_equal(copy.indexed_surface_faces(self.ref, "first"), self.expected)
                copy.db.execute("DROP TABLE surface_faces")
                copy.db.execute("DROP TABLE surface_face_sets")
            with closing(BranchStore(path)) as old:
                with self.assertRaises(SurfaceIndexUnavailable):
                    old.indexed_surface_faces(self.ref, "first", [1])
                with ThreadPoolExecutor(max_workers=2) as workers:
                    self.assertCountEqual(workers.map(old.ensure_surface_face_index, [self.ref, self.ref]), [True, False])
                np.testing.assert_array_equal(old.indexed_surface_faces(self.ref, "first"), self.expected)
                self.assertEqual(old.get_asset(self.ref), self.asset)

    def test_missing_rows_and_invalid_hash_never_publish_partial_repairs(self):
        self.store.db.execute("DELETE FROM surface_faces WHERE face_id=7")
        with self.assertRaises(SurfaceIndexUnavailable):
            self.store.indexed_surface_faces(self.ref, "first", [7])
        self.store.db.execute("UPDATE geometry_blobs SET body=x'00'")
        with self.assertRaisesRegex(WorldError, "source model bytes"):
            self.store.ensure_surface_face_index(self.ref)
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM surface_faces").fetchone()[0], 22)
        self.store.db.execute("UPDATE geometry_blobs SET body=?", (self.blob,))
        self.assertTrue(self.store.ensure_surface_face_index(self.ref))
        self.store.db.execute("UPDATE surface_faces SET vertices=zeroblob(72) WHERE face_id=7")
        with self.assertRaisesRegex(WorldError, "triangle differs"):
            validate_surface_face_indexes(self.store)

    def test_uploaded_query_accelerators_match_the_immutable_part(self):
        self.assertIn("prismatic_profile", self.asset["parts"][0])
        for field in ("$.prismatic_profile.side_face_ids[0]", "$.inventory.prismatic_profile_summary.ring_count",
                      "$.radial_bounds", "$.inventory.radial_bounds"):
            with self.subTest(field=field):
                self.store.db.execute("SAVEPOINT summary_check")
                try:
                    self.store.db.execute("UPDATE octree_query_parts SET metadata=json_set(metadata,?,99)", (field,))
                    with self.assertRaisesRegex(WorldError, "geometric summary"):
                        validate_surface_face_indexes(self.store)
                finally:
                    self.store.db.execute("ROLLBACK TO summary_check")
                    self.store.db.execute("RELEASE summary_check")
