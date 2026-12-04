"""Snapshot-bound voxel datum fitting, pose-aware composition and local refinement."""

import unittest
from copy import deepcopy
from unittest.mock import patch

import trimesh

from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.errors import WorldError
from angrid.core.world import read_json
from angrid.persistence.document_format import validate_geometry
from tests.test_geometry_projection_tool import import_mesh


class CellEvidenceChainTests(unittest.TestCase):
    def setUp(self):
        self.session = Session(read_json(EMPTY_WORLD))
        self.addCleanup(self.session.close)
        ref, asset = import_mesh(self.session, trimesh.creation.box(extents=[2, 2, 2]), voxel_size_m=.125)
        self.box = {"entity_id": "measured", "part_id": asset["parts"][0]["part_id"], "asset_ref": ref}

    def call(self, name, **arguments):
        reply = self.session.invoke(name, arguments, expected_revision=self.session.revision)
        self.assertEqual(reply["status"], "ok", reply.get("error"))
        return reply["result"]

    def face(self, selection, axis):
        measured = self.call("geometry-measure-cells", selection=selection, max_nodes=65536)
        interval = measured["support_intervals_m"][axis]["min"]
        selected = self.call("geometry-select-cells", selection=selection, depth=17, states=["boundary"],
                             slice_axis=axis, slice_m=sum(interval)/2, max_nodes=65536)
        return selected["selection"]

    def test_use_returned_arguments_to_refine_then_recheck_snapshot(self):
        store = self.session._store
        with patch.object(store, "surface_bytes", side_effect=AssertionError("pure cell query read mesh")):
            face = self.face(self.box, "x")
            first = self.call("geometry-fit-cell-datum", selection=face, kind="plane", max_nodes=65536)
            self.assertEqual(first["status"], "fitted")
            self.assertEqual(first["source_triangle_reads"], 0)
            plan = first["recheck"]
            follow = plan["read"]
            observed = self.call(follow["name"], **follow["arguments"])
            self.assertEqual(observed["selection"]["asset_ref"], self.box["asset_ref"])
            self.assertTrue(observed["cells"])
            refine = plan["source_refinement_options"][0]
            self.assertTrue(refine["include_diagnostics"])
        before = self.session.world["version"]
        with patch.object(store, "surface_bytes", wraps=store.surface_bytes) as source:
            self.call(refine["name"], **refine["arguments"])
            source.assert_called_once()
        entity = next(e for e in self.session.world["entities"] if e["id"] == self.box["entity_id"])
        updated_ref = entity["geometry_ref"]
        self.assertNotEqual(updated_ref, self.box["asset_ref"])
        self.assertEqual(self.session.world["version"], before + 1)

        with patch.object(store, "surface_bytes", side_effect=AssertionError("stale reference read mesh")):
            current_world = deepcopy(self.session.world)
            # A fresh base version alone cannot make an old spatial plan current.
            stale = {**refine["arguments"], "base_version": current_world["version"]}
            with patch.object(store, "put_asset", wraps=store.put_asset) as write:
                result = self.session.invoke(refine["name"], stale, expected_revision=self.session.revision)
                write.assert_not_called()
            self.assertEqual(result["status"], "failed")
            self.assertIn("asset_ref", result["error"])
            self.assertEqual(current_world, self.session.world)
            self.assertEqual(self.session.invoke("geometry-fit-cell-datum",
                             {"selection": face, "kind": "plane"})["status"], "failed")
            old = self.call("geometry-fit-cell-datum", selection=face, kind="plane", max_nodes=65536,
                            branch=first["branch"], step=first["step"])
            self.assertEqual(old["datum"], first["datum"])
            self.assertEqual(old["recheck"], plan)
            current_face = self.face({**self.box, "asset_ref": updated_ref}, "x")
            newest = self.call("geometry-fit-cell-datum", selection=current_face, kind="plane", max_nodes=65536)
            self.assertEqual(newest["selection"]["asset_ref"], updated_ref)
            self.assertEqual(newest["finest_cell_size_m"], first["finest_cell_size_m"]/2)
            self.assertGreater(newest["boundary_cell_count"], 0)

    def test_angles_follow_world_pose_and_degenerate_fit_stays_unresolved(self):
        other = {**self.box, "entity_id": "turned"}
        self.call("instantiate_geometry_asset", base_version=self.session.world["version"],
                  entity_id=other["entity_id"], asset_ref=other["asset_ref"], translation_m=[-8, 2, 5])
        self.call("geometry-rotate", base_version=self.session.world["version"], ids=["turned"],
                  axis="z", angle_deg=39, pivot_m=[.2, -.3, .5])
        with patch.object(self.session._store, "surface_bytes", side_effect=AssertionError("angle query read mesh")):
            left = self.face(self.box, "x")
            right = {**left, "entity_id": "turned"}
            result = self.call("geometry-measure-cell-datum-angle", left=left, right=right, max_nodes=65536)
            self.assertEqual(result["status"], "model_conditional")
            self.assertAlmostEqual(result["nominal_angle_deg"], 39)
            low, high = result["conditional_angle_interval_deg"]
            self.assertLess(low, 39)
            self.assertLess(39, high)
            single = {**left, "regions": [result["left"]["direction_witness_regions"][0]]}
            unknown = self.call("geometry-measure-cell-datum-angle", left=single, right=right)
            self.assertEqual(unknown["status"], "unresolved")
            self.assertIsNone(unknown["nominal_angle_deg"])
            self.assertIsNone(unknown["conditional_angle_interval_deg"])

    def test_budgeted_rechecks_distinguish_tree_reads_and_pair_tests(self):
        passage = {"selection": self.box, "region": {"depth": 0, "morton": 0}, "axis": "x", "max_nodes": 1}
        with patch.object(self.session._store, "surface_bytes", side_effect=AssertionError("recheck read mesh")):
            unread = self.call("geometry-check-cell-passage", **passage)
            self.assertTrue(unread["unread_regions"])
            self.assertEqual(unread["refinement_regions"], [])
            self.assertEqual(unread["recheck"]["selection"]["regions"], unread["unread_regions"])
            self.assertNotIn("source_refinement_options", unread["recheck"])
            budget = self.call("geometry-check-cell-passage", **passage, max_contacts=0)
            self.assertGreater(budget["retry_max_contacts"], 0)
            self.assertIsNone(budget["recheck"])
            pairs = self.call("geometry-compare-cell-material", left=self.box, right=self.box,
                              max_nodes=128, max_pairs=1)
            self.assertEqual(pairs["pair_retry_action"], "increase_max_pairs")
            self.assertEqual(pairs["recheck"], {"left": None, "right": None})

    def test_material_separation_proof_preserves_volume_bounds_and_requires_a_gap(self):
        other = {**self.box, "entity_id": "other"}
        self.call("instantiate_geometry_asset", base_version=self.session.world["version"],
                  entity_id="other", asset_ref=self.box["asset_ref"], translation_m=[15, 0, 0])
        self.call("geometry-rotate", base_version=self.session.world["version"], ids=["other"],
                  axis="z", angle_deg=17, pivot_m=[15, 0, 0])
        args = dict(left=self.box, right=other, max_nodes=65536)
        with patch.object(self.session, "_separated_motion_pairs", return_value={}):
            reference = self.call("geometry-compare-cell-material", **args)
        fast = self.call("geometry-compare-cell-material", **args)
        self.assertEqual(fast["status"], "separated")
        self.assertEqual(fast["pair_tests"], 0)
        for key in ("overlap_volume_interval_m3", "intersection_dimension_interval",
                    "a_minus_b_volume_interval_m3", "b_minus_a_volume_interval_m3"):
            self.assertEqual(fast[key], reference[key])
        self.assertEqual(fast["geometry_reads"]["indexed_node_lookups"], 2)
        contact = self.call("geometry-compare-cell-material", left=self.box, right=self.box,
                            measure="intersection", max_pairs=1)
        self.assertNotIn("separation_proof", contact)
        self.assertNotEqual(contact["status"], "separated")
        self.assertNotIn("a_minus_b_volume_interval_m3", contact)

    def test_open_checks_material_volume_and_separation_metadata(self):
        store = self.session._store
        for path, value in (("$.indexed_material_cell_counts.solid", -1),
                            ("$.indexed_root_volume.largest_leaves[0][1]", -1),
                            ("$.inventory.occupied_representation_bounds_m.max[0]", -1)):
            with self.subTest(path=path), self.assertRaisesRegex(WorldError, "stored octree"), store.atomic():
                store.db.execute("UPDATE octree_query_parts SET metadata=json_set(metadata, ?, ?)", (path, value))
                validate_geometry(store)
        validate_geometry(store)
