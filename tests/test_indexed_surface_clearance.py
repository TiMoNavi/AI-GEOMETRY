"""Regression cases for the public, indexed surface distance query."""

import math
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import patch

import numpy as np
from trimesh.triangles import closest_point

from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.world import geometry_world, read_json
from angrid.geometry.assets.surface_bvh import SurfaceBVH
from angrid.geometry.spatial.oriented_box import BoxFrame
from angrid.transport.call_log import visualization_receipt


TOOL = "geometry-measure-cell-clearance"


class IndexedSurfaceClearanceTests(unittest.TestCase):
    def setUp(self):
        self.session = Session(read_json(EMPTY_WORLD))
        self.addCleanup(self.session.close)

    def call(self, tool, **args):
        reply = self.session.invoke(tool, args, expected_revision=self.session.revision)
        self.assertEqual(reply["status"], "ok", reply.get("error"))
        return reply["result"]

    def plate(self, width=1, depth=1, thickness=.25):
        return self.call("geometry-create-plate", width_m=width, depth_m=depth,
                         thickness_m=thickness, voxel_size_m=.125)["asset_ref"]

    def place(self, ref, name, offset):
        self.call("instantiate_geometry_asset", base_version=self.session.world["version"],
                  entity_id=name, asset_ref=ref, translation_m=offset)
        return {"entity_id": name, "part_id": "plate"}

    def test_rotated_world_witness_paging_and_same_asset_cache(self):
        ref = self.plate()
        lower = self.place(ref, "lower", [5, -3, 0])
        upper = self.place(ref, "upper", [5, -3, 2])
        self.call("geometry-rotate", base_version=self.session.world["version"], ids=["lower"],
                  pivot_m=[5, -3, 0], axis="y", angle_deg=37)
        args = dict(metric="indexed_surface", moving=lower, fixed=upper)
        # The tilted plate attains its maximum world Z at local x=0, z=.25.
        gap = 2 - .25 * math.cos(math.radians(37))
        with patch.object(self.session._store, "surface_bytes", side_effect=AssertionError("source read")):
            limited = self.call(TOOL, **args, max_nodes=1, max_pairs=1)
            self.assertLessEqual(limited["visited_pairs"], 1)
            self.assertLessEqual(limited["candidate_pairs_checked"], 1)
            self.assertEqual(limited["geometry_reads"]["surface_bvh_builds"], 1)
            self.assertGreaterEqual(limited["geometry_reads"]["surface_bvh_cache_hits"], 1)
            changed_threshold = self.session.invoke(TOOL, {"continuation_ref": limited["continuation_ref"],
                                                           "threshold_m": .1})
            self.assertEqual(changed_threshold["status"], "failed")
            full = self.call(TOOL, continuation_ref=limited["continuation_ref"])
            warm = self.call(TOOL, **args)
        self.assertEqual(warm["geometry_reads"]["surface_bvh_builds"], 0)
        self.assertEqual(warm["geometry_reads"]["surface_bvh_cache_hits"], 2)
        self.assertEqual(warm["geometry_basis"], "indexed_triangle_surfaces")
        self.assertTrue(warm["distance_exact"])
        for bound in warm["distance_interval_m"]:
            self.assertAlmostEqual(bound, gap)
        for key in ("distance_interval_m", "evidence", "visited_pairs", "triangle_pairs_tested"):
            self.assertEqual(full[key], warm[key])

        evidence = warm["evidence"]
        self.assertAlmostEqual(math.dist(*evidence["points_m"]), gap)
        entities = {e["id"]: e for e in geometry_world(self.session.world)["entities"]}
        for side, entity_id, point in zip(("a", "b"), ("lower", "upper"), evidence["points_m"]):
            self.assertEqual(evidence[f"part_{side}_id"], "plate")
            faces = self.session._store.indexed_surface_faces(ref, "plate", [evidence[f"face_{side}"]])
            frame = BoxFrame(entities[entity_id])
            world_face = np.array([[frame.point(v) for v in faces[0]]], dtype=float)
            np.testing.assert_allclose(closest_point(world_face, [point])[0], point, rtol=0, atol=1e-12)

    def test_inclusive_threshold_and_edited_asset_history(self):
        body = self.place(self.plate(), "body", [0, 0, 0])
        probe = self.place(self.plate(.125, .125, .125), "probe", [.4375, .4375, .25])
        args = dict(metric="indexed_surface", moving=body, fixed=probe)
        original = self.call(TOOL, **args)
        self.assertEqual(original["distance_interval_m"], [0, 0])
        invalid_metric = self.session.invoke(TOOL, {**args, "metric": "material", "threshold_m": .1})
        self.assertEqual(invalid_metric["status"], "failed")
        for invalid in (-1, True):
            rejected = self.session.invoke(TOOL, {**args, "threshold_m": invalid})
            self.assertEqual(rejected["status"], "failed")
        self.call("geometry-edit-plate-hole", base_version=self.session.world["version"],
                  entity_id="body", width_m=.5)
        changed = self.call(TOOL, **args)
        gap = .1875
        self.assertEqual(changed["distance_interval_m"], [gap, gap])
        self.assertNotEqual(original["moving"]["asset_ref"], changed["moving"]["asset_ref"])
        for threshold, meets in ((gap, True), (math.nextafter(gap, math.inf), False)):
            page = self.call(TOOL, **args, threshold_m=threshold, max_nodes=1, max_pairs=1)
            self.assertEqual(page["threshold_m"], threshold)
            pending = visualization_receipt(TOOL, args, page, {})
            self.assertEqual(pending["outcome"], "unresolved")
            self.assertIn("待判定", pending["result_summary"])
            decided = self.call(TOOL, continuation_ref=page["continuation_ref"])
            self.assertIs(decided["meets_threshold"], meets)
            saved = visualization_receipt(TOOL, {}, decided, {})
            self.assertEqual(saved["outcome"], "completed")
            self.assertEqual(saved["result_summary"], f"表面净距 {'≥' if meets else '<'} {threshold} m")
            if not meets:
                self.assertIn(f"见证 body/plate 面 {decided['evidence']['face_a']}", saved["evidence_summary"])
                self.assertIn(f"见证 probe/plate 面 {decided['evidence']['face_b']}", saved["evidence_summary"])
                self.assertEqual(saved["evidence"]["segments"], [decided["evidence"]["points_m"]])
        original_again = self.call(TOOL, **args, branch=original["branch"], step=original["step"])
        self.assertEqual(original_again["distance_interval_m"], [0, 0])
        self.assertEqual(original_again["moving"]["asset_ref"], original["moving"]["asset_ref"])

    def test_previous_faces_retested_at_new_pose_and_discarded_after_edit(self):
        moving = self.place(self.plate(), "body", [0, 0, 0])
        fixed = self.place(self.plate(.125, .125, .125), "probe", [.4375, .4375, .3125])
        args = dict(metric="indexed_surface", moving=moving, fixed=fixed, threshold_m=.125)
        first = self.call(TOOL, **args)
        self.assertIs(first["meets_threshold"], False)

        def shift_probe(dz):
            self.call("translate", base_version=self.session.world["version"], ids=["probe"], delta=[0, 0, dz], unit="m")

        shift_probe(.015625)
        moved = self.call(TOOL, **args, max_nodes=1, max_pairs=1)
        self.assertTrue(moved["prior_face_pair_retested"])
        self.assertIs(moved["meets_threshold"], False)
        self.assertEqual(moved["triangle_pairs_tested"], 1)
        self.assertEqual(moved["visited_pairs"], 0)
        self.assertAlmostEqual(math.dist(*moved["evidence"]["points_m"]), .078125)
        shift_probe(-.5)
        stale = self.call(TOOL, **args, max_nodes=1, max_pairs=1)
        self.assertTrue(stale["prior_face_pair_retested"])
        self.assertIsNone(stale["meets_threshold"])
        self.assertEqual(stale["candidate_pairs_checked"], 1)
        resolved = self.call(TOOL, continuation_ref=stale["continuation_ref"])
        self.assertIs(resolved["meets_threshold"], False)
        self.call("geometry-edit-plate-hole", base_version=self.session.world["version"],
                  entity_id="body", width_m=.5)
        shift_probe(.015625)
        edited = self.call(TOOL, **args)
        self.assertIs(edited["meets_threshold"], True)
        self.assertNotIn("prior_face_pair_retested", edited)

    def test_cold_threshold_proof_uses_only_root_bounds(self):
        ref = self.plate()
        moving = self.place(ref, "body", [0, 0, 0])
        fixed = self.place(ref, "probe", [0, 0, 4])
        for threshold in (1, 0):
            result = self.call(TOOL, moving=moving, fixed=fixed, metric="indexed_surface", threshold_m=threshold)
            self.assertIs(result["meets_threshold"], True)
            self.assertIsNone(result["distance_interval_m"][1])
            self.assertIsNone(result["evidence"])
            self.assertEqual(result["visited_pairs"], 0)
            self.assertEqual(result["geometry_reads"]["surface_bvh_builds"], 0)
            self.assertEqual(result["geometry_reads"]["indexed_surface_face_reads"], 0)
            receipt = visualization_receipt(TOOL, {}, result, {})
            self.assertEqual(receipt["result_summary"], f"表面净距 ≥ {threshold} m")
            self.assertIn(f"距离下界 {result['distance_interval_m'][0]} m", receipt["evidence_summary"])
            self.assertNotIn("距离上界", receipt["evidence_summary"])
            self.assertNotIn("evidence", receipt)

    def test_missing_index_uses_existing_bounds_and_recovers_after_preparation(self):
        ref = self.plate()
        body = self.place(ref, "lower", [0, 0, 0])
        other = self.place(ref, "upper", [0, 0, 4])
        args = dict(metric="indexed_surface", moving=body, fixed=other)
        self.session._store.db.execute("DELETE FROM surface_face_sets")
        with patch.object(self.session._store, "surface_bytes", side_effect=AssertionError("source read")):
            far = self.call(TOOL, **args, threshold_m=1)
            self.assertIs(far["meets_threshold"], True)
            self.assertEqual(far["triangle_pairs_tested"], 0)
            missing = self.session.invoke(TOOL, args)
            self.assertEqual(missing["status"], "failed")
            self.assertIn("surface face index", missing["error"])
            self.call("model-prepare-surface-index", asset_ref=ref)
            repaired = self.call(TOOL, **args)
        self.assertEqual(repaired["distance_interval_m"], [3.75, 3.75])
        self.assertEqual(repaired["geometry_reads"]["surface_bvh_builds"], 1)

    def test_parts_over_build_cap_keep_indexed_octree_distance_and_witnesses(self):
        ref = self.plate()
        moving = self.place(ref, "body", [0, 0, 0])
        fixed = self.place(ref, "probe", [0, 0, .375])
        args = dict(metric="indexed_surface", moving=moving, fixed=fixed)
        with patch("angrid.persistence.store.SURFACE_BVH_MAX_FACES", 1):
            old = self.call(TOOL, **args)
        new = self.call(TOOL, **args)
        self.assertEqual(old["geometry_reads"]["surface_bvh_builds"], 0)
        self.assertGreater(old["geometry_reads"]["indexed_node_lookups"], 0)
        self.assertEqual(new["geometry_reads"]["surface_bvh_builds"], 1)
        for report in (old, new):
            self.assertEqual(report["distance_interval_m"], [.125, .125])
            self.assertEqual(report["geometry_basis"], "indexed_triangle_surfaces")
            self.assertEqual(math.dist(*report["evidence"]["points_m"]), .125)
            self.assertEqual(report["source_mesh_decodes"], 0)

    def test_concurrent_readers_share_build_and_release_session_lock(self):
        ref = self.plate()
        asset = self.session._store.indexed_asset(ref, self.session._lock, include_surface=True)
        building, finish = Event(), Event()

        def build(triangles):
            building.set()
            if not finish.wait(10):
                raise TimeoutError("test did not release BVH constructor")
            return SurfaceBVH(triangles)

        with patch("angrid.geometry.assets.surface_bvh.SurfaceBVH", side_effect=build) as constructor:
            with ThreadPoolExecutor(max_workers=3) as workers:
                leader = workers.submit(asset.read_surface_bvh, "plate")
                try:
                    self.assertTrue(building.wait(10))
                    acquired = self.session._lock.acquire(timeout=2)
                    self.assertTrue(acquired, "building a local BVH held the session lock")
                    if acquired:
                        self.session._lock.release()
                    followers = [workers.submit(asset.read_surface_bvh, "plate") for _ in range(2)]
                finally:
                    finish.set()
                tree = leader.result(timeout=10)
                self.assertTrue(all(worker.result(timeout=10) is tree for worker in followers))
            constructor.assert_called_once()
