import unittest
from copy import deepcopy

import numpy as np
import trimesh

from angrid.generators.chair import generate_chair
from angrid.geometry.io.glb_voxelization import voxelize_glb
from angrid.geometry.editing.refinement import refine_boundary_leaf
from angrid.geometry.assets.native_geometry import chair_to_voxel_asset
from angrid.geometry.editing.part_editing import edit_part
from angrid.geometry.assets.source_mesh import load_source_part_mesh
from angrid.geometry.assets.voxel_assets import _asset_digest, validate_voxel_asset
from angrid.core.errors import WorldError


def refine_one_face(asset, blob, name):
    part = next(p for p in asset["parts"] if p["part_id"] == name)
    leaf = next(node for node in part["octree"]["nodes"] if node.get("state") == "boundary")
    return refine_boundary_leaf(asset, blob, name, leaf["depth"], leaf["morton"])


class PartEditingTests(unittest.TestCase):
    def test_detaching_native_chair_parts_preserves_analytic_surfaces_and_refinements(self):
        asset = refine_one_face(chair_to_voxel_asset(generate_chair()), b"", "seat")
        rest, seat, untouched, info = edit_part(asset, b"", "seat")
        self.assertIsNone(untouched)
        self.assertEqual(info["operation"], "extract_part")
        self.assertEqual(seat[0]["source"], {"format": "angrid_native"})
        self.assertEqual(seat[0]["recipe"]["part_ids"], ["seat"])
        self.assertEqual(seat[0]["refinement_history"], asset["refinement_history"])
        self.assertFalse(rest[0]["refinement_history"])
        originals = {p["part_id"]: p for p in asset["parts"]}
        for manifest, blob, errors in (rest, seat):
            self.assertIsNone(blob)
            self.assertEqual(errors, {})
            for part in manifest["parts"]:
                self.assertEqual(part, originals[part["part_id"]])
        legs, back, _, _ = edit_part(rest[0], b"", "back")
        self.assertEqual(len(legs[0]["parts"]), 4)
        self.assertEqual(back[0]["parts"], [originals["back"]])
        corrupted = deepcopy(back[0])
        corrupted["recipe"]["part_ids"] = ["seat"]
        corrupted["asset_ref"] = _asset_digest(corrupted)
        with self.assertRaisesRegex(WorldError, "subset"):
            validate_voxel_asset(corrupted)

    def test_bisecting_distant_part_shares_cap_vertices_and_retains_untouched_blob(self):
        scene = trimesh.Scene()
        for name, x in (("left", 0), ("right", 1e8)):
            transform = np.eye(4)
            transform[0, 3] = x
            scene.add_geometry(trimesh.creation.box(), node_name=name, geom_name=name, transform=transform)
        blob = scene.export(file_type="glb")
        asset = refine_one_face(voxelize_glb(blob, .25), blob, "left")
        negative, positive, untouched, receipt = edit_part(asset, blob, "right",
                                                         ([1e8 + .5, .5, .5], [1, .03, .02]))
        self.assertEqual(untouched[0]["parts"], [asset["parts"][0]])
        self.assertEqual(untouched[0]["refinement_history"], asset["refinement_history"])
        self.assertEqual(untouched[0]["source_blob_ref"], asset["source_blob_ref"])
        self.assertIsNone(untouched[1])
        caps = []
        for side, (manifest, derived_blob, errors) in (("negative", negative), ("positive", positive)):
            mesh = load_source_part_mesh(derived_blob, manifest, manifest["parts"][0])
            self.assertTrue(mesh.is_watertight)
            self.assertTrue(mesh.is_winding_consistent)
            self.assertLess(errors["right"], 2e-8)
            self.assertAlmostEqual(receipt[side]["stored_volume_m3"], .5, places=7)
            cap = mesh.triangles[receipt[side]["cap_face_ids"]]
            caps.append(cap)
        np.testing.assert_array_equal(caps[0], caps[1][:, ::-1])

    def test_bisecting_native_chair_leaves_other_parts_exactly_queryable(self):
        asset = refine_one_face(chair_to_voxel_asset(generate_chair()), b"", "back")
        a, b, rest, receipt = edit_part(asset, b"", "seat", ([.19, 0, 0], [1, 0, 0]))
        self.assertEqual(rest[0]["parts"], [p for p in asset["parts"] if p["part_id"] != "seat"])
        self.assertEqual(rest[0]["refinement_history"], asset["refinement_history"])
        self.assertEqual(rest[0]["source"]["format"], "angrid_native")
        total = sum(receipt[side]["stored_volume_m3"] for side in ("positive", "negative"))
        self.assertAlmostEqual(total, receipt["source_volume_m3"], places=8)
        for manifest, blob, errors in (a, b):
            self.assertEqual(manifest["parts"][0]["part_id"], "seat")
            self.assertTrue(blob)
            self.assertLess(errors["seat"], 1e-7)

    def test_search_and_legacy_direct_cut_preserve_identical_faces_and_caps(self):
        scene = trimesh.Scene()
        scene.add_geometry(trimesh.creation.icosphere(subdivisions=2), node_name="sphere")
        blob = scene.export(file_type="glb")
        asset = voxelize_glb(blob, .20)
        plane = (np.array([0, 0, 1.25]), np.array([.05, .03, 1.]))
        left, right, _, report = edit_part(asset, blob, "sphere", plane)
        self.assertEqual(report["search_method"], "octree")
        self.assertGreater(report["visited_nodes"], 0)
        self.assertLess(report["candidate_triangle_count"], report["source_triangle_count"])

        legacy = deepcopy(asset)
        del legacy["parts"][0]["surface_evidence"]
        for node in legacy["parts"][0]["octree"]["nodes"]:
            node.pop("surface_refs", None)
        legacy["asset_ref"] = _asset_digest(legacy)
        direct_left, direct_right, _, direct = edit_part(legacy, blob, "sphere", plane)
        self.assertEqual(direct["search_method"], "direct")
        self.assertEqual(direct["candidate_triangle_count"], direct["source_triangle_count"])
        for key, indexed, reference in (("negative", left, direct_left), ("positive", right, direct_right)):
            self.assertEqual(report[key], direct[key])
            self.assertEqual(indexed[1], reference[1])
