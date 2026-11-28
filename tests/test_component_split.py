from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
import trimesh

from angrid.application.session import Session
from angrid.core.world import read_json, world_poses
from angrid.geometry.assets.source_mesh import load_source_part_mesh
from angrid.geometry.editing.component_split import _face_groups


ROOT = Path(__file__).resolve().parents[1]


class ComponentSplitTests(unittest.TestCase):
    def call(self, session, name, **args):
        response = session.invoke(name, args, expected_revision=session.revision)
        self.assertEqual(response["status"], "ok", response.get("error"))
        return response["result"]

    def test_open_sheets_touching_at_a_vertex_stay_independently_addressable(self):
        mesh = trimesh.Trimesh(vertices=[[0,0,0], [1,0,0], [0,1,0], [-1,0,0], [0,-1,0]],
                               faces=[[0,1,2],[0,3,4]], process=False)
        result = _face_groups(mesh)
        self.assertEqual([(ids.tolist(), kind) for ids, kind, _ in result],
                         [([0], "open_surface"), ([1], "open_surface")])

    def test_possible_cavity_touching_the_outer_wall_is_kept_with_the_body(self):
        outer = trimesh.creation.box(extents=[2, 2, 2])
        inner = trimesh.creation.box()
        inner.apply_translation([.5, 0, 0])
        inner.invert()
        other = trimesh.creation.box()
        other.apply_translation([4, 0, 0])
        groups = _face_groups(trimesh.util.concatenate([outer, inner, other]))
        self.assertEqual([(ids.tolist(), kind, holes) for ids, kind, holes in groups],
                         [(list(range(24)), "unresolved_closed_surface", None),
                          (list(range(24, 36)), "solid_body", 0)])

    def test_cavity_stays_with_body_and_source_faces_and_poses_survive_replay(self):
        with TemporaryDirectory(dir=ROOT / "competition" / "AI-Geometry-Models") as directory:
            outer = trimesh.creation.box(extents=[2, 2, 2])
            cavity = trimesh.creation.box()
            cavity.invert()
            other = trimesh.creation.box()
            other.apply_translation([5, 0, 0])
            scene = trimesh.Scene()
            scene.add_geometry(trimesh.util.concatenate([outer, cavity, other]), node_name="body")
            scene.add_geometry(trimesh.creation.box(), node_name="spare")
            path = Path(directory) / "split.glb"
            path.write_bytes(scene.export(file_type="glb"))
            db = Path(directory) / "test.angrid"
            initial = read_json(ROOT / "examples/m1/empty.json")
            with closing(Session(initial, db_path=db)) as session:
                ref = self.call(session, "import_model", source_path=str(path), voxel_size_m=.25)["asset_ref"]
                self.call(session, "geometry-create-assembly", base_version=0, entity_id="parent", translation_m=[5,2,1])
                for name in ("body", "body-component-1"):
                    self.call(session, "instantiate_geometry_asset", base_version=session.world["version"],
                              asset_ref=ref, entity_id=name, translation_m=[1, 3, 4])
                    self.call(session, "geometry-reparent-entity", base_version=session.world["version"],
                              entity_id=name, parent_id="parent", keep_world=False)
                self.call(session, "geometry-rotate", ids=["parent"], base_version=session.world["version"],
                          axis="z", pivot_m=[0, 0, 0], angle_deg=38)
                before = session.world
                pose = world_poses(before)["body"]
                args = {"base_version": before["version"], "entity_id":"body", "part_id":"body", "asset_ref":ref}
                revision = session.revision
                preview = self.call(session, "geometry-preview-split-components", asset_ref=ref, part_id="body")
                self.assertTrue(preview["can_split"])
                self.assertEqual(preview["component_count"], 2)
                single = self.call(session, "geometry-preview-split-components", asset_ref=ref, part_id="spare")
                self.assertFalse(single["can_split"])
                self.assertEqual(single["component_count"], 1)
                self.assertEqual(session.revision, revision)
                self.assertEqual(session.world, before)
                bad = session.invoke("geometry-split-components", {**args, "asset_ref": "stale"},
                                     expected_revision=revision)
                self.assertEqual(bad["status"], "failed")
                self.assertEqual(before, session.world)
                envelope = {"expected_revision": session.revision, "call_id": "detach-once"}
                reply = session.invoke("geometry-split-components", args, **envelope)
                self.assertEqual(reply["status"], "ok", reply.get("error"))
                self.assertEqual(reply, session.invoke("geometry-split-components", args, **envelope))
                receipt = reply["result"]["step"]["geometry_edit"]
                self.assertEqual(receipt["voxel_basis"], "revoxelized_at_source_import_pitch")
                self.assertEqual(receipt["prior_finest_cell_size_m"], .25)
                components = receipt["components"]
                self.assertEqual([{k: row[k] for k in candidate}
                                  for row, candidate in zip(components, preview["components"], strict=True)],
                                 preview["components"])
                self.assertEqual([item["cavity_count"] for item in components], [1, 0])
                self.assertEqual([item["face_count"] for item in components], [24, 12])
                for child in (*[c["entity_id"] for c in components], receipt["remaining_entity_id"]):
                    self.assertEqual(world_poses(session.world)[child], pose)
                copy = next(e for e in session.world["entities"] if e["id"] == "body-component-1")
                self.assertEqual(copy["geometry_ref"], ref)
                after = session.world
                self.call(session, "history_undo")
                self.assertEqual(session.world, before)
                self.call(session, "history_redo")
                self.assertEqual(session.world, after)
            # Document reopening must be able to reconstruct the split pieces from archived source bytes.
            path.unlink()
            with closing(Session(initial, db_path=db)) as reopened:
                self.assertEqual(reopened.world, after)
                source = reopened._store.get_asset(ref)
                blob = reopened._store.surface_bytes(source)
                parent_mesh = load_source_part_mesh(blob, source, next(p for p in source["parts"] if p["part_id"] == "body"))
                all_ids = []
                for component in components:
                    manifest = reopened._store.get_asset(component["asset_ref"])
                    self.assertEqual(manifest["source_blob_ref"], source["source_blob_ref"])
                    part, = manifest["parts"]
                    subset = part["component_source"]["source_face_ids"]
                    all_ids.extend(subset)
                    mesh = load_source_part_mesh(blob, manifest, part)
                    np.testing.assert_array_equal(mesh.triangles, parent_mesh.triangles[subset])
                    exported = self.call(reopened, "model-export-geometry", entity_ids=[component["entity_id"]],
                                         surface="indexed", mode="parts", verify_mesh=True)
                    span, = exported["meshes"][0]["triangle_sources"]
                    self.assertEqual(span["component_source"]["source_face_ids"], subset)
                self.assertEqual(sorted(all_ids), list(range(len(parent_mesh.faces))))
