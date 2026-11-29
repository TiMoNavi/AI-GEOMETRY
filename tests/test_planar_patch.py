"""Regression cases for connected patch scope, source provenance and invalid offsets."""

from base64 import b64decode
from contextlib import closing
from io import BytesIO
from pathlib import Path
import unittest
from unittest.mock import patch

import numpy as np
import trimesh

from angrid.application.session import Session
from angrid.geometry.io.glb_voxelization import voxelize_glb
from angrid.geometry.editing.planar_patch import inspect_planar_patch, offset_planar_patch
from angrid.geometry.assets.source_mesh import load_source_part_mesh
from angrid.core.world import read_json


EMPTY = Path(__file__).resolve().parents[1] / "examples/m1/empty.json"


class PlanarPatchTests(unittest.TestCase):
    def test_indexed_offset_updates_original_entity_and_preserves_old_snapshot(self):
        with closing(Session(read_json(EMPTY))) as session:
            def call(name, **args):
                reply = session.invoke(name, args, expected_revision=session.revision)
                self.assertEqual(reply["status"], "ok", reply.get("error"))
                return reply["result"]

            asset = call("import_model", source_path="GLTF/AI_Geometry_Input.glb", part_ids=["A002"],
                         voxel_size_m=.1)
            call("instantiate_geometry_asset", asset_ref=asset["asset_ref"], entity_id="original",
                 base_version=0, translation_m=[-6.5, -1.25, 0.])
            target = dict(entity_id="original", part_id="A002", surface_policy="indexed_only")
            cap = call("geometry-measure-section", **target, plane_normal=[0, 0, 1], plane_point_m=[0, 0, 2.5],
                       coordinate_space="asset_local")
            seed = cap["coplanar_face_ids"][0]
            with patch.object(session._store, "surface_bytes", side_effect=AssertionError("unexpected source read")):
                selected = call("geometry-inspect-planar-patch", **target, seed_face_id=seed)
                self.assertEqual(selected["normal"], [0., 0., 1.])
                self.assertEqual(selected["patch_area_m2"], 6.25)
                edit = call("geometry-offset-planar-patch", **target, seed_face_id=seed, asset_ref=selected["asset_ref"],
                            base_version=1, offset_m=.5)
                self.assertEqual(edit["step"]["geometry_edit"]["surface_policy"], "indexed_only")
                for result in (selected, edit):
                    self.assertEqual(result["geometry_reads"]["source_blob_reads"], 0)
                    self.assertEqual(result["geometry_reads"]["indexed_surface_face_reads"], 12)
                self.assertEqual([e["id"] for e in session.world["entities"]], ["original"])
                for step, height, volume in [(1, 2.5, 15.625), (2, 3., 18.75)]:
                    result = call("model-export-geometry", branch="main", step=step, entity_ids=["original"],
                                  surface="indexed", mode="parts", verify_mesh=True)
                    mesh = trimesh.load_scene(BytesIO(b64decode(result["content_base64"])), file_type="glb").to_geometry()
                    np.testing.assert_allclose(mesh.bounds[:, 1], [0., height])
                    self.assertEqual(mesh.volume, volume)
                    self.assertTrue(mesh.is_watertight)
                session._store.db.execute("DELETE FROM surface_faces WHERE face_id=3")
                denied = session.invoke("geometry-inspect-planar-patch", {**target, "seed_face_id": seed})
                self.assertEqual(denied["status"], "failed")
                self.assertIn("missing indexed triangle", denied["error"])
                denied_edit = session.invoke("geometry-offset-planar-patch", {
                    **target, "base_version": 2, "asset_ref": edit["step"]["geometry_edit"]["after_ref"],
                    "seed_face_id": seed, "offset_m": .1}, expected_revision=session.revision)
                self.assertEqual(denied_edit["status"], "failed")
                self.assertIn("missing indexed triangle", denied_edit["error"])
                self.assertEqual(session.world["version"], 2)

    def test_multipart_indexed_offset_refuses_before_reading_or_modifying_siblings(self):
        with closing(Session(read_json(EMPTY))) as session:
            def run(name, **args):
                return session.invoke(name, args, expected_revision=session.revision)

            asset = run("import_model", source_path="GLTF/AI_Geometry_Input.glb", part_ids=["B001", "B002"],
                        voxel_size_m=.2)
            self.assertEqual(asset["status"], "ok", asset.get("error"))
            ref = asset["result"]["asset_ref"]
            placed = run("instantiate_geometry_asset", base_version=0, entity_id="assembly", asset_ref=ref,
                         translation_m=[0, 0, 0])
            self.assertEqual(placed["status"], "ok")
            with patch.object(session._store, "surface_bytes", side_effect=AssertionError("unexpected source read")):
                denied = run("geometry-offset-planar-patch", entity_id="assembly", part_id="B002", asset_ref=ref,
                             seed_face_id=0, offset_m=.5, base_version=1, surface_policy="indexed_only")
            self.assertEqual(denied["status"], "failed")
            self.assertIn("single-part instance", denied["error"])
            self.assertEqual(denied["geometry_reads"]["indexed_surface_face_reads"], 0)
            self.assertEqual(session.world["version"], 1)
            self.assertEqual(session.world["entities"][0]["geometry_ref"], ref)

    def test_same_plane_on_a_disconnected_shell_stays_fixed(self):
        first, second = trimesh.creation.box(), trimesh.creation.box()
        second.apply_translation([2, 0, 0])
        scene = trimesh.Scene()
        scene.add_geometry(trimesh.util.concatenate([first, second]), node_name="pair")
        blob = scene.export(file_type="glb")
        asset = voxelize_glb(blob, .25)
        mesh = load_source_part_mesh(blob, asset, asset["parts"][0])
        # Edit a side wall inwards. The second component has faces in the same plane.
        seed = int(np.flatnonzero((mesh.face_normals[:, 1] > .99) & (mesh.triangles_center[:, 0] < 1))[0])
        selected = inspect_planar_patch(asset, blob, "pair", seed)
        self.assertEqual(selected["selected_face_count"], 2)
        self.assertEqual(selected["search_method"], "octree")
        self.assertEqual(selected["patch_area_m2"], 1)
        after, saved, report = offset_planar_patch(asset, blob, "pair", seed, -.125)
        restored = load_source_part_mesh(saved, after, after["parts"][0])
        expected = mesh.copy()
        vertices = np.unique(mesh.faces[selected["selected_face_ids"]])
        expected.vertices[vertices, 1] -= .125
        np.testing.assert_array_equal(restored.triangles, expected.triangles)
        self.assertEqual(report["affected_adjacent_face_count"], 8)
        self.assertEqual(report["max_fixed_vertex_displacement_m"], 0)
        self.assertEqual(report["max_offset_error_m"], 0)
        self.assertTrue(restored.is_volume)
        self.assertAlmostEqual(restored.volume, 1.875)

    def test_public_seed_on_leaf_edit_shared_instance_and_reject_stale_or_collapsed_offsets(self):
        with closing(Session(read_json(EMPTY))) as session:
            def invoke(name, **args):
                return session.invoke(name, args, expected_revision=session.revision)

            def call(name, **args):
                reply = invoke(name, **args)
                self.assertEqual(reply["status"], "ok", reply.get("error"))
                return reply["result"]

            asset = call("geometry-create-plate", width_m=.25, depth_m=.125, thickness_m=.125, voxel_size_m=.03125)
            for entity_id, x in (("one", .5), ("two", 1)):
                call("instantiate_geometry_asset", base_version=session.world["version"], entity_id=entity_id,
                     asset_ref=asset["asset_ref"], translation_m=[x, 0, 0])
            target = {"entity_id": "one", "part_id": "plate"}
            # On a shared grid plane the observer selects the upper half-open
            # layer. Read inside the last occupied layer, whose leaf includes the cap.
            top = call("geometry-observe-cells", **target, levels=17, axis="z", slice_m=.125 - .03125 / 2)
            seed = None
            for cell in top["cells"]:
                if cell["state"] == "boundary":
                    page = call("geometry-read-cell-surface", **target, depth=cell["depth"], morton=cell["morton"])
                    seed = next((p["face_id"] for p in page["patches"] if p["dimension"] == 2 and p["normal"][2] > .99),
                                None)
                    if seed is not None:
                        break
            patch = call("geometry-inspect-planar-patch", **target, seed_face_id=seed)
            self.assertEqual(patch["patch_area_m2"], .25 * .125)
            args = {**target, "seed_face_id": seed, "asset_ref": patch["asset_ref"]}
            for invalid in (0, -.125, -.25):
                with self.subTest(invalid=invalid):
                    self.assertEqual(invoke("geometry-offset-planar-patch", **args, base_version=2,
                                            offset_m=invalid)["status"], "failed")
                    self.assertEqual(session.world["version"], 2)

            edited = call("geometry-offset-planar-patch", **args, base_version=2, offset_m=.03125)
            after_ref = edited["step"]["geometry_edit"]["after_ref"]
            self.assertNotEqual(after_ref, asset["asset_ref"])
            edited_top = call("geometry-inspect-planar-patch", **target, seed_face_id=seed)
            fixed_top = call("geometry-inspect-planar-patch", entity_id="two", part_id="plate", seed_face_id=seed)
            comparison = call("geometry-measure-constraint", first=edited_top["datum"], first_entity_id="one",
                              second=fixed_top["datum"], second_entity_id="two", relation="coplanar",
                              branch=edited_top["branch"], step=edited_top["step"])
            self.assertEqual(comparison["distance_residual_m"], .03125)
            self.assertEqual(comparison["angle_residual_deg"], 0)
            self.assertEqual(invoke("geometry-offset-planar-patch", **args, base_version=3, offset_m=.03125)["status"],
                             "failed")
            self.assertEqual(session.world["version"], 3)
            self.assertEqual(call("geometry-inspect-planar-patch", **target, seed_face_id=seed,
                                  branch="main", step=2)["asset_ref"], patch["asset_ref"])
            instances = {entity["id"]: entity["geometry_ref"] for entity in session.world["entities"]}
            self.assertEqual(instances, {"one": after_ref, "two": asset["asset_ref"]})
            export = call("model-export-geometry", entity_ids=["one"], mode="parts", surface="source")
            mesh = trimesh.load_scene(BytesIO(b64decode(export["content_base64"])), file_type="glb",
                                      process=False).to_geometry()
            self.assertTrue(mesh.is_volume)
            self.assertTrue(mesh.unique_faces().all())
            self.assertEqual(len(mesh.faces), 12)
            self.assertEqual(mesh.volume, .25 * .125 * .15625)
