"""Authoring through the public tool executor, historical queries and document roundtrips."""

from base64 import b64decode
from contextlib import closing
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import trimesh

from angrid.application.documents import Documents
from angrid.geometry.queries.geometry_point import query_point_to_part
from angrid.application.session import Session
from angrid.geometry.editing.refinement import refine_region
from angrid.core.world import read_json


EMPTY = Path(__file__).resolve().parents[1] / "examples/m1/empty.json"
WIDE = .03125
NARROW = WIDE / 2
MID = .0625
HALF_THICKNESS = .0078125
OFFSETS = (0, .0146484375, .0166015625, .046875)


class GeometryAuthoringTests(unittest.TestCase):
    def call(self, session, name, **args):
        response = session.invoke(name, args, expected_revision=session.revision)
        self.assertEqual(response["status"], "ok", (name, response.get("error")))
        return response["result"]

    def instantiate(self, session, ref, entity_id, x):
        return self.call(session, "instantiate_geometry_asset", base_version=session.world["version"],
                         asset_ref=ref, entity_id=entity_id, translation_m=[x, 0, 0])

    def plates(self, session):
        ref = self.call(session, "geometry-create-plate")["asset_ref"]
        self.instantiate(session, ref, "A", 0)
        self.instantiate(session, ref, "B", .25)
        return ref

    def refs(self, session, **snapshot):
        result = self.call(session, "state_read", **snapshot)
        return {entity["id"]: entity["geometry_ref"] for entity in result["world"]["entities"]
                if "geometry_ref" in entity}

    def edit(self, session, width, **options):
        return self.call(session, "geometry-edit-plate-hole", base_version=session.world["version"],
                         entity_id="A", width_m=width, **options)["step"]["geometry_edit"]

    def distances(self, session, entity_id, **snapshot):
        x = MID + (.25 if entity_id == "B" else 0)
        distances = []
        for offset in OFFSETS:
            query = self.call(session, "query_point_to_part", entity_id=entity_id, part_id="plate",
                              point_m=[x + offset, MID, HALF_THICKNESS], **snapshot)
            value = query["signed_distance_m"]
            self.assertEqual(query["point_classification"], "inside" if value < 0 else "outside")
            self.assertEqual(query["asset_ref"], self.refs(session, **snapshot)[entity_id])
            distances.append(value)
        return distances

    def test_split_keep_one_side_reuses_entity_and_undo_recovers_the_entire_source(self):
        for side, x_bounds in (("positive", [.53125, .625]), ("negative", [.5, .53125])):
            with self.subTest(side=side), closing(Session(read_json(EMPTY))) as session:
                ref = self.call(session, "geometry-create-plate")["asset_ref"]
                self.instantiate(session, ref, "target", .5)
                args = dict(base_version=1, entity_id="target", part_id="plate",
                            plane_point_m=[.03125, 0, 0], plane_normal=[1, 0, 0], keep_side=side)
                result = self.call(session, "geometry-split-part", **args)["step"]["geometry_edit"]
                self.assertEqual(result["keep_side"], side)
                self.assertEqual(self.refs(session), {"target": result["retained_ref"]})
                output = self.call(session, "model-export-geometry", surface="source", mode="parts", verify_mesh=True)
                scene = trimesh.load_scene(BytesIO(b64decode(output["content_base64"])), file_type="glb", process=False)
                mesh = scene.to_geometry()
                span, = output["meshes"][0]["triangle_sources"]
                lineage = span["cut_provenance"]
                self.assertEqual(lineage["parent"]["asset_ref"], ref)
                self.assertEqual(lineage["parent"]["source_face_ids"], result[side]["source_face_ids"])
                self.assertEqual(lineage["side"], side)
                disk_span, = next(iter(scene.geometry.values())).metadata["angrid"]["triangle_sources"]
                self.assertEqual(disk_span["cut_provenance"], lineage)
                occupied = self.call(session, "model-export-geometry", surface="voxel", mode="parts")
                shell, = occupied["meshes"][0]["triangle_sources"]
                self.assertEqual(shell["triangle_fidelity"], "boundary_of_included_occupancy_cells")
                self.assertNotIn("cut_provenance", shell)
                self.assertTrue(mesh.is_volume)
                self.assertEqual(mesh.bounds[:, 0].tolist(), x_bounds)
                self.call(session, "history_undo")
                self.assertEqual(self.refs(session), {"target": ref})
                original = self.call(session, "model-export-geometry", surface="source", mode="parts")
                self.assertNotIn("cut_provenance", original["meshes"][0]["triangle_sources"][0])
                self.call(session, "history_redo")
                self.assertEqual(self.refs(session), {"target": result["retained_ref"]})

    def test_two_plane_cuts_compose_original_face_ids_after_reopening(self):
        with TemporaryDirectory() as directory:
            database = Path(directory) / "cuts.sqlite3"
            with closing(Session(read_json(EMPTY), db_path=database)) as session:
                original = self.call(session, "geometry-create-plate")["asset_ref"]
                self.instantiate(session, original, "piece", 0)
                first = self.call(session, "geometry-split-part", base_version=1, entity_id="piece",
                                  part_id="plate", plane_point_m=[.03125, 0, 0],
                                  plane_normal=[1, 0, 0], keep_side="positive")["step"]["geometry_edit"]
            with closing(Session(read_json(EMPTY), db_path=database)) as session:
                second = self.call(session, "geometry-split-part", base_version=2, entity_id="piece",
                                   part_id="plate", plane_point_m=[0, .03125, 0],
                                   plane_normal=[0, 1, 0], keep_side="positive")["step"]["geometry_edit"]
                output = self.call(session, "model-export-geometry", surface="source", mode="parts")
                lineage = output["meshes"][0]["triangle_sources"][0]["cut_provenance"]
                parent_ids = second["positive"]["source_face_ids"]
                expected = [first["positive"]["source_face_ids"][i] if i is not None else None for i in parent_ids]
                self.assertEqual(lineage["parent"]["asset_ref"], first["retained_ref"])
                self.assertEqual(lineage["parent"]["source_face_ids"], parent_ids)
                self.assertEqual(lineage["first_traced_input"]["asset_ref"], original)
                self.assertEqual(lineage["first_traced_input"]["source_face_ids"], expected)
                self.assertTrue(any(i is not None and j is None for i, j in zip(parent_ids, expected)))

    def test_shared_pair_preview_edit_resize_section_refinement_and_glb(self):
        with closing(Session(read_json(EMPTY))) as session:
            solid = self.plates(session)
            self.assertEqual(self.refs(session), {"A": solid, "B": solid})
            before = session.head, session.world["version"], session.revision
            wide = self.call(session, "geometry-preview-plate-hole", entity_id="A", width_m=WIDE)
            narrow = self.call(session, "geometry-preview-plate-hole", entity_id="A", width_m=NARROW)
            self.assertNotEqual(narrow["after_ref"], wide["after_ref"])
            self.assertEqual((session.head, session.world["version"], session.revision), before)
            self.assertEqual(self.distances(session, "A"), [-HALF_THICKNESS] * 4)
            self.assertEqual(session.invoke("read_geometry_asset", {"asset_ref": wide["after_ref"]})["status"],
                             "failed")
            args = {"entity_id": "A", "base_version": before[1],
                    "width_m": WIDE, "preview_ref": wide["preview_ref"]}
            envelope = {"call_id": "cut-A", "expected_revision": before[2], "branch": "main"}
            first = session.invoke("geometry-edit-plate-hole", args, **envelope)
            self.assertEqual(first["status"], "ok", first.get("error"))
            self.assertEqual(session.invoke("geometry-edit-plate-hole", args, **envelope), first)
            self.assertEqual(session.revision, before[2] + 1)
            edit = first["result"]["step"]
            self.assertEqual(edit["hit_ids"], ["A"])
            self.assertEqual(edit["geometry_edit"]["after_ref"], wide["after_ref"])
            self.assertEqual(self.refs(session), {"A": wide["after_ref"], "B": solid})
            self.assertEqual(self.distances(session, "A"), [WIDE / 2, .0009765625, -.0009765625, -HALF_THICKNESS])
            self.assertEqual(self.distances(session, "B"), [-HALF_THICKNESS] * 4)
            self.assertEqual(self.distances(session, "A", step=before[0]), [-HALF_THICKNESS] * 4)

            for z in (.001, HALF_THICKNESS, .015):
                section = self.call(session, "geometry-measure-section", entity_id="A", part_id="plate",
                                    plane_point_m=[0, 0, z], plane_normal=[0, 0, 1])
                self.assertEqual(section["area_status"], "determined")
                self.assertEqual(len(section["contours"]), 2)
                self.assertAlmostEqual(section["section_area_m2"], .125**2 - WIDE**2)
            for surface in ("exact", "voxel"):
                result = self.call(session, "model-export-geometry", entity_ids=["A"], surface=surface)
                mesh = trimesh.load_scene(BytesIO(b64decode(result["content_base64"])),
                                          file_type="glb", process=False).to_geometry()
                self.assertTrue(mesh.is_watertight)
                self.assertEqual(mesh.euler_number, 0)
                if surface == "exact":
                    self.assertAlmostEqual(mesh.volume, (.125**2 - WIDE**2) * 2 * HALF_THICKNESS)

            # Exercise the existing refinement API on the exact version the public tool stored.
            asset = self.call(session, "read_geometry_asset", asset_ref=wide["after_ref"])
            wall = [MID + WIDE / 2, MID, HALF_THICKNESS]
            refined, report = refine_region(asset, b"", "plate", [wall, wall],
                                            target_cell_size_m=HALF_THICKNESS / 2, max_child_tests=128)
            self.assertGreater(report["splits"], 0)
            self.assertTrue(report["met_surface_resolution"])
            point = query_point_to_part(refined, b"", "plate", [MID, MID, HALF_THICKNESS])
            self.assertEqual(point["signed_distance_m"], WIDE / 2)

            resized = self.edit(session, NARROW)
            self.assertGreater(resized["surface_index_rebuild"]["reused_face_coverage"], 0)
            self.assertGreater(resized["surface_index_rebuild"]["restored_cells"], 0)
            self.assertEqual(resized["before_ref"], wide["after_ref"])
            self.assertEqual(resized["after_ref"], narrow["after_ref"])
            self.assertEqual(resized["recipe"]["base_asset_ref"], solid)
            # This material was removed by the wide preview and is restored after narrowing.
            self.assertLess(self.distances(session, "A")[1], 0)
            self.assertEqual(self.distances(session, "A")[0], NARROW / 2)

    def test_old_preview_rejected_after_entity_moves(self):
        with closing(Session(read_json(EMPTY))) as session:
            solid = self.plates(session)
            preview = self.call(session, "geometry-preview-plate-hole", entity_id="A", width_m=WIDE)
            self.call(session, "translate", base_version=session.world["version"],
                      ids=["A"], unit="m", delta=[0, 0, .1])
            version = session.world["version"]
            rejected = session.invoke("geometry-edit-plate-hole",
                                      {"base_version": version, "entity_id": "A", "width_m": WIDE,
                                       "preview_ref": preview["preview_ref"]}, expected_revision=session.revision)
            self.assertEqual(rejected["status"], "failed")
            self.assertEqual(session.world["version"], version)
            self.assertEqual(self.refs(session), {"A": solid, "B": solid})

    def test_undo_redo_fork_reopen_native_document_and_history_archive(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "workspace.sqlite3"
            with closing(Documents(Session(read_json(EMPTY), db_path=path), path)) as documents:
                with documents.use("default") as session:
                    solid = self.plates(session)
                    wide = self.edit(session, WIDE)["after_ref"]
                    self.call(session, "history_undo")
                    self.assertEqual(self.refs(session), {"A": solid, "B": solid})
                    self.call(session, "history_redo")
                    self.assertEqual(self.refs(session), {"A": wide, "B": solid})
                    self.call(session, "history_undo")
                    narrow = self.edit(session, NARROW)["after_ref"]
                    fork = session.branch
                    self.assertNotEqual(fork, "main")
                    self.assertNotEqual(narrow, wide)
                    archive = self.call(session, "history_read", include_record=True)["record"]
                with documents.export_file("default") as exported:
                    body = exported.read_bytes()
                copied = documents.import_file(BytesIO(body), len(body))
                with documents.use(copied["id"]) as copy:
                    self.assertEqual(self.distances(copy, "A", branch="main", step=3)[0], WIDE / 2)
                    self.assertEqual(self.distances(copy, "A", branch=fork, step=3)[0], NARROW / 2)
                    self.assertEqual(self.refs(copy), {"A": narrow, "B": solid})
            with closing(Session.from_record(None, db_path=path)) as reopened:
                self.assertEqual(reopened.branch, fork)
                self.assertEqual(self.refs(reopened, branch="main", step=3), {"A": wide, "B": solid})
                self.assertEqual(self.refs(reopened), {"A": narrow, "B": solid})
            with closing(Session.from_record(archive)) as restored:
                self.assertEqual(self.distances(restored, "A")[0], NARROW / 2)
                self.assertEqual(self.distances(restored, "B"), [-HALF_THICKNESS] * 4)

    def test_original_chair_candidate_instantiates_and_exports_through_assembly(self):
        with closing(Session(read_json(EMPTY))) as session:
            candidate = self.call(session, "generate_chair_asset")
            old_ref = candidate["asset_ref"]
            self.assertEqual(self.call(session, "read_geometry_asset", asset_ref=old_ref)["asset_format"], 1)
            self.instantiate(session, old_ref, "chair", 0)
            current = self.refs(session)["chair"]
            self.assertNotEqual(current, old_ref)
            self.assertEqual(self.call(session, "read_geometry_asset", asset_ref=current)["asset_format"], 2)
            names = {part["part_id"] for part in candidate["parts"]}
            self.call(session, "geometry-create-assembly", base_version=session.world["version"], entity_id="room",
                      translation_m=[1, 0, 0])
            self.call(session, "geometry-reparent-entity", base_version=session.world["version"],
                      entity_id="chair", parent_id="room", keep_world=False)
            seat = self.call(session, "geometry-measure-surface-area", entity_id="chair", part_id="seat")
            self.assertEqual(seat["translation_m"], [1, 0, 0])
            self.assertEqual(seat["source_completeness_basis"], "native_analytic_boundary_all_faces")
            self.assertAlmostEqual(seat["surface_area_m2"], .4)
            for mode in ("assembly", "parts"):
                result = self.call(session, "model-export-geometry", entity_ids=["room"],
                                   mode=mode, surface="voxel")
                scene = trimesh.load_scene(BytesIO(b64decode(result["content_base64"])),
                                           file_type="glb", process=False)
                if mode == "parts":
                    self.assertEqual(set(scene.geometry), names)
                else:
                    self.assertEqual(set(scene.geometry), {"assembly"})
                self.assertAlmostEqual(scene.bounds[0][0], 1)
                self.assertAlmostEqual(scene.bounds[1][0], 1.4)
                self.assertAlmostEqual(scene.to_geometry().volume, .019, places=8)
            receipt = self.call(session, "geometry-extract-part", base_version=session.world["version"],
                                entity_id="chair", part_id="seat", new_entity_id="seat-entity")
            by_id = {item["id"]: item for item in session.world["entities"]}
            self.assertEqual(by_id["chair"]["geometry_ref"], receipt["step"]["geometry_edit"]["retained_ref"])
            self.assertEqual({part["part_id"] for part in self.call(
                session, "read_geometry_asset", asset_ref=by_id["chair"]["geometry_ref"])["parts"]},
                names - {"seat"})
            for entity_id, expected_parts in (("seat-entity", {"seat"}), ("chair", names - {"seat"})):
                output = self.call(session, "model-export-geometry", entity_ids=[entity_id],
                                   mode="parts", surface="source")
                self.assertEqual({item["part_id"] for item in output["sources"]}, expected_parts)
