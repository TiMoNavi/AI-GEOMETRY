"""Persistent public edits of a multi-part fixture with an editable profile."""

from contextlib import closing
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
import trimesh

from angrid.application.documents import Documents, EMPTY_WORLD
from angrid.application.session import Session
from angrid.importers.gltf import MODEL_ROOT
from angrid.core.world import read_json


class ParametricPartTests(unittest.TestCase):
    def call(self, session, name, **args):
        outcome = session.invoke(name, args, expected_revision=session.revision)
        self.assertEqual(outcome["status"], "ok", outcome.get("error"))
        return outcome["result"]

    def edit(self, session, **args):
        return self.call(session, "geometry-edit-parametric-parts", base_version=session.world["version"],
                         entity_id="fixture", **args)["step"]["geometry_edit"]

    def test_reopen_undo_reedit_and_source_coverage(self):
        with TemporaryDirectory(dir=MODEL_ROOT) as folder:
            path, db = Path(folder, "fixture.glb"), Path(folder, "fixture.sqlite")
            scene = trimesh.Scene()
            scene.add_geometry(trimesh.creation.box(extents=[2, 1, .2]), node_name="plate")
            slider = trimesh.creation.box(extents=[1, 1, .2])
            slider.apply_translation([3, 0, 0])
            scene.add_geometry(slider, node_name="slider")
            path.write_bytes(scene.export(file_type="glb"))
            binding = dict(reference_width_m=2, axis_u=[1, 0, 0], axis_v=[0, 0, 1],
                           rings=[dict(id="pad", part_id="plate", ring_index=0, move_factor=.5, circle_source="pad")],
                           extrusions=[dict(part_id="plate", outer="pad")],
                           translations=[dict(part_id="slider", factor=1)], circle_sides=32)
            with closing(Session(read_json(EMPTY_WORLD), db_path=db)) as session:
                imported = self.call(session, "import_model", source_path=str(path), voxel_size_m=.25)
                for i, name in enumerate(("fixture", "original")):
                    self.call(session, "instantiate_geometry_asset", base_version=i, asset_ref=imported["asset_ref"],
                              entity_id=name, translation_m=[0, 0, 0])
                first = self.edit(session, binding=binding, width_m=3)
                rounded = self.edit(session, profile_mode="circle")
                self.assertEqual(rounded["base_asset_ref"], imported["asset_ref"])
                self.assertEqual(rounded["before_ref"], first["after_ref"])
                self.assertNotEqual(rounded["after_ref"], first["after_ref"])
            with closing(Session(read_json(EMPTY_WORLD), db_path=db)) as session:
                shifted = self.edit(session, width_m=4)
                self.assertEqual(shifted["profile_mode"], "circle")
                self.assertEqual(shifted["base_asset_ref"], imported["asset_ref"])
                src = self.call(session, "geometry-measure-projection", entity_id="fixture", part_ids=["plate"],
                                plane_normal=[0, -1, 0])
                self.assertTrue(src["source_complete"])
                self.assertAlmostEqual(src["projected_area_m2"], 2, places=6)
                exterior = np.asarray(src["covered_regions"][0]["exterior_uv_m"][:-1])
                self.assertEqual(len(exterior), 32)
                np.testing.assert_allclose(exterior.mean(axis=0), [2, .5], atol=1e-6)
                for name in ("fixture", "original"):
                    bounds = self.call(session, "query_entity_bounds", entity_id=name, part_id="slider")
                    expected = 5.5 if name == "fixture" else 3.5
                    self.assertAlmostEqual(bounds["source_geometry_bounds_world_m"]["min"][0], expected)
                version = session.world["version"]
                erroneous = dict(binding, extrusions=[dict(part_id="slider", outer="pad")], translations=[])
                failed = session.invoke("geometry-edit-parametric-parts", {"entity_id": "fixture",
                                        "base_version": version, "binding": erroneous},
                                        expected_revision=session.revision)
                self.assertEqual(failed["status"], "failed")
                self.assertEqual(version, session.world["version"])
                self.call(session, "history_undo")
                self.assertEqual(session.world["entities"][0]["geometry_ref"], rounded["after_ref"])
                self.assertEqual(self.edit(session, width_m=4)["after_ref"], shifted["after_ref"])
            with closing(Documents(Session.from_record(None, db_path=db), db)) as documents:
                with documents.export_file("default") as exported:
                    encoded = exported.read_bytes()
                cloned = documents.import_file(BytesIO(encoded), len(encoded))
                with documents.use(cloned["id"]) as reopened:
                    latest = self.call(reopened, "read_geometry_asset", asset_ref=shifted["after_ref"])
                    self.assertEqual(latest["parametric_parts"]["binding"], binding)
                    self.assertEqual(self.edit(reopened, width_m=3)["after_ref"], rounded["after_ref"])

    def test_reject_taper_for_constant_extrusion(self):
        with TemporaryDirectory(dir=MODEL_ROOT) as folder, closing(Session(read_json(EMPTY_WORLD))) as session:
            scene = trimesh.Scene()
            scene.add_geometry(trimesh.creation.cone(radius=.5, height=1, sections=8), node_name="taper")
            path = Path(folder, "taper.glb")
            path.write_bytes(scene.export(file_type="glb"))
            asset = self.call(session, "import_model", source_path=str(path), voxel_size_m=.25)
            self.call(session, "instantiate_geometry_asset", base_version=0, entity_id="fixture",
                      asset_ref=asset["asset_ref"], translation_m=[0, 0, 0])
            binding = dict(reference_width_m=1, axis_u=[1, 0, 0], axis_v=[0, 0, 1],
                           rings=[dict(id="cut", part_id="taper", ring_index=0)],
                           extrusions=[dict(part_id="taper", outer="cut")])
            reply = session.invoke("geometry-edit-parametric-parts", {"base_version": 1, "binding": binding,
                                   "entity_id": "fixture"}, expected_revision=session.revision)
            self.assertEqual(reply["status"], "failed")
            self.assertEqual(session.world["version"], 1)
            self.assertEqual(session.world["entities"][0]["geometry_ref"], asset["asset_ref"])

    def test_oblique_float32_prism_with_explicit_fitting_tolerance(self):
        with TemporaryDirectory(dir=MODEL_ROOT) as folder, closing(Session(read_json(EMPTY_WORLD))) as session:
            scene = trimesh.Scene()
            mesh = trimesh.creation.box(extents=[2, 1, .2])
            rotation = trimesh.transformations.rotation_matrix(.76, [1, 2, 3])
            mesh.apply_transform(rotation)
            scene.add_geometry(mesh, node_name="insert")
            path = Path(folder, "oblique.glb")
            path.write_bytes(scene.export(file_type="glb"))
            imported = self.call(session, "import_model", source_path=str(path), voxel_size_m=.25)
            transform = np.asarray(imported["source"]["source_to_asset"]).reshape((4, 4))
            axes = transform[:3, :3] @ rotation[:3, :3]
            self.call(session, "instantiate_geometry_asset", base_version=0, asset_ref=imported["asset_ref"],
                      entity_id="fixture", translation_m=[0, 0, 0])
            binding = dict(reference_width_m=2, axis_u=axes[:, 0].tolist(), axis_v=axes[:, 1].tolist(),
                           profile_tolerance_m=1e-6, rings=[dict(id="rim", part_id="insert", ring_index=0,
                                                               circle_source="rim")],
                           extrusions=[dict(part_id="insert", outer="rim")])
            receipt = self.edit(session, binding=binding, profile_mode="circle")
            self.assertEqual(receipt["max_source_fit_tolerance_m"], 1e-6)
            projection = self.call(session, "geometry-measure-projection", entity_id="fixture",
                                   part_ids=["insert"], plane_normal=axes[:, 2].tolist())
            self.assertAlmostEqual(projection["projected_area_m2"], 2, places=6)
