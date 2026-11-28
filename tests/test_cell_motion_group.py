"""An accessory can block a group; an untested accessory stays unresolved."""

from contextlib import closing
from unittest import TestCase
from unittest.mock import patch

from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.world import read_json


class GroupMotionTests(TestCase):
    def test_budget_and_group_coverage_through_dispatch(self):
        with closing(Session(read_json(EMPTY_WORLD))) as session:
            def call(name, **args):
                reply = session.invoke(name, args, expected_revision=session.revision)
                self.assertEqual(reply["status"], "ok", reply.get("error"))
                return reply["result"]

            asset = call("geometry-create-plate", width_m=1, depth_m=1, thickness_m=1, voxel_size_m=.125)
            for name, x in (("panel", 10), ("handle", 0), ("obstacle", 0)):
                call("instantiate_geometry_asset", base_version=session.world["version"], asset_ref=asset["asset_ref"],
                     entity_id=name, translation_m=[x, 0, 0])
            selection = {"entity_id": "panel", "part_id": "plate"}
            with patch.object(session._store, "surface_bytes", side_effect=AssertionError("source read")):
                solid = call("geometry-select-cells", selection=selection, depth=3, states=["solid"])["selection"]
                local = {**solid, "regions": solid["regions"][:1]}
                handle = {**local, "entity_id": "handle"}
                fixed = [{**local, "entity_id": "obstacle"}]
                cases = [("motion-check-cell-translation", {"delta_m": [0, 0, -.01]}),
                         ("motion-check-cell-rotation", {"axis": "z", "pivot_m": [0, 0, 0],
                                                         "angle_range_deg": [0, 0]})]
                revision = session.revision
                for name, args in cases:
                    self.assertEqual(call(name, moving=[local], obstacles=fixed, **args)["status"], "clear")
                    group = {"moving": [local, handle], "obstacles": fixed, **args}
                    limited = call(name, **group, max_pairs=1)
                    self.assertEqual(limited["status"], "unresolved")
                    self.assertEqual(limited["pairs"][1]["stop_reason"], "group_pair_budget_reached")
                    found = call(name, **group)
                    self.assertEqual(found["pair_tests"], sum(p["pair_tests"] for p in found["pairs"]))
                    self.assertEqual([p["status"] for p in found["pairs"]], ["clear", "blocked"])
                    self.assertEqual(found["status"], "blocked")
                    self.assertEqual(found["source_triangle_reads"], 0)
                self.assertEqual(revision, session.revision)

    def test_rotation_pages_keep_snapshot_pairs_and_skip_previously_read_index(self):
        name = "motion-check-cell-rotation"
        with closing(Session(read_json(EMPTY_WORLD))) as session:
            def call(tool, **args):
                reply = session.invoke(tool, args, expected_revision=session.revision)
                self.assertEqual(reply["status"], "ok", reply.get("error"))
                return reply["result"]

            asset = call("geometry-create-plate", width_m=1, depth_m=1, thickness_m=1, voxel_size_m=.125)
            for entity in ("leaf", "chair"):
                call("instantiate_geometry_asset", entity_id=entity, asset_ref=asset["asset_ref"],
                     base_version=session.world["version"], translation_m=[0, 0, 0])
            group = dict(moving=[{"entity_id": "leaf", "part_id": "plate"}],
                         obstacles=[{"entity_id": "chair", "part_id": "plate"}], pivot_m=[0, 0, 0],
                         axis="z", angle_range_deg=[0, 0])
            expected = call(name, **group, max_pairs=65536)
            page = call(name, **group, max_pairs=1)
            self.assertIn("continuation_ref", page)
            self.assertTrue(page["pairs"][0]["pending_pair_examples"])
            ref = page["continuation_ref"]
            step = page["step"]
            call("translate", ids=["chair"], unit="m", delta=[20, 0, 0], base_version=session.world["version"])
            for invalid in ({"step": step + 1}, {"axis": "z"}, {"max_pairs": 0}):
                self.assertEqual(session.invoke(name, {"continuation_ref": ref, **invalid})["status"], "failed")
            with patch.object(session._store, "indexed_asset", side_effect=AssertionError("reopened asset")), \
                 patch.object(session._store, "surface_bytes", side_effect=AssertionError("read source")):
                for _ in range(100):
                    previous = page["pair_tests_total"]
                    page = call(name, continuation_ref=page["continuation_ref"], max_pairs=3, step=step)
                    self.assertEqual(page["pair_tests_total"], previous + page["pair_tests"])
                    self.assertEqual(page["geometry_reads"]["indexed_node_lookups"], 0)
                    self.assertEqual(page["source_triangle_reads"], 0)
                    if "continuation_ref" not in page:
                        break
            self.assertNotIn("continuation_ref", page)
            self.assertEqual(page["status"], "blocked")
            self.assertEqual(page["step"], step)
            self.assertEqual(page["pair_tests_total"], expected["pair_tests"])
            self.assertEqual(page["pairs"][0]["overlap_intervals_deg"], expected["pairs"][0]["overlap_intervals_deg"])
            self.assertEqual(session.invoke(name, {"continuation_ref": ref})["status"], "failed")
            self.assertEqual(call(name, **group)["status"], "clear")
