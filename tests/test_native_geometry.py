from copy import deepcopy
import unittest

from angrid.generators.chair import generate_chair_asset
from angrid.geometry.queries.geometry_point import query_point_to_part
from angrid.geometry.assets.voxel_assets import _asset_digest, _cell_bounds, validate_voxel_asset
from angrid.geometry.queries.leaf_surface import read_leaf_surface_patches
from angrid.geometry.editing.refinement import refine_region
from angrid.geometry.assets.dependencies import ParameterDependencyGraph
from angrid.geometry.assets.native_geometry import (
    _plate, chair_to_voxel_asset, generate_plate_asset, native_part_mesh, plate_hole_changes, set_plate_hole,
)
from angrid.core.errors import WorldError


class NativeGeometryTests(unittest.TestCase):
    def test_chair_keeps_legacy_candidate_and_both_lattices(self):
        for pitch, count in ((0.025, 1216), (0.0125, 9728)):
            with self.subTest(pitch=pitch):
                candidate = generate_chair_asset({"voxel_size_m": pitch})
                original = deepcopy(candidate)
                asset = chair_to_voxel_asset(candidate)
                self.assertEqual(original, candidate)
                self.assertEqual(asset["recipe"]["candidate_ref"], candidate["asset_ref"])
                self.assertEqual([p["part_id"] for p in asset["parts"]], candidate["voxel_grid"]["part_ids"])
                self.assertEqual(sum(p["octree"]["occupied_cells"] for p in asset["parts"]), count)
                self.assertNotIn("source_blob_ref", asset)
                self.assertEqual(asset["bounds_m"], candidate["object"]["bounds_m"])
                meshes = [native_part_mesh(part) for part in asset["parts"]]
                self.assertTrue(all(m.is_watertight and m.is_winding_consistent for m in meshes))
                self.assertAlmostEqual(sum(m.volume for m in meshes), candidate["object"]["volume_m3"])
                self.assertEqual(asset["asset_ref"], chair_to_voxel_asset(candidate)["asset_ref"])

    def test_plate_surface_is_versioned_and_does_not_need_imported_bytes(self):
        base = generate_plate_asset()
        derived = set_plate_hole(base, width_m=0.03125)
        self.assertEqual(derived["recipe"]["base_asset_ref"], base["asset_ref"])
        self.assertNotIn("hole", base["recipe"])
        self.assertNotEqual(base["asset_ref"], derived["asset_ref"])
        part = derived["parts"][0]
        mesh = native_part_mesh(part)
        self.assertTrue(mesh.is_watertight and mesh.is_winding_consistent)
        self.assertAlmostEqual(mesh.volume, (0.125**2 - 0.03125**2) * 0.015625)
        def reject_blob_read():
            self.fail("native geometry asked for imported bytes")
        for dx, expected in [(0, 15.625), (14.6484375, 0.9765625), (16.6015625, -0.9765625),
                             (46.875, -7.8125)]:
            xyz = [0.0625 + dx / 1000, 0.0625, 0.0078125]
            for asset, distance in ((base, -7.8125), (derived, expected)):
                result = query_point_to_part(asset, reject_blob_read, "plate", xyz)
                self.assertEqual(result["geometry_basis"], "native_analytic_surface")
                self.assertEqual(result["signed_distance_m"] * 1000, distance)
                self.assertEqual(result["point_classification"], "inside" if distance < 0 else "outside")

    def test_narrow_off_grid_hole_survives_refinement_then_resize(self):
        base = generate_plate_asset()
        center = [0.0390625, 0.0595703125]
        pitch = base["voxel_size_m"]
        wide = set_plate_hole(base, width_m=4*pitch, center_m=center)
        narrow = set_plate_hole(wide, width_m=pitch/2)
        self.assertEqual(narrow["recipe"]["hole"]["center_m"], center)
        self.assertEqual(narrow["asset_ref"], set_plate_hole(base, width_m=pitch/2, center_m=center)["asset_ref"])
        middle = [*center, 0.009765625]
        restored = [center[0] + pitch, *middle[1:]]
        self.assertGreater(query_point_to_part(wide, b"", "plate", restored)["signed_distance_m"], 0)
        self.assertLess(query_point_to_part(narrow, b"", "plate", restored)["signed_distance_m"], 0)
        wall = [center[0]+pitch/4, *middle[1:]]
        refined, report = refine_region(narrow, b"", "plate", [wall, wall],
                                        target_cell_size_m=pitch/2, max_child_tests=64)
        self.assertGreater(report["splits"], 0)
        self.assertEqual(query_point_to_part(refined, b"", "plate", middle)["signed_distance_m"], pitch/4)
        self.assertIs(set_plate_hole(refined, width_m=pitch/2), refined)
        part = refined["parts"][0]
        leaves = []
        for node in part["octree"]["nodes"]:
            if node.get("state") == "boundary":
                bounds = _cell_bounds(part["octree"], node["depth"], node["morton"])
                if all(lo <= x <= hi for lo, x, hi in zip(bounds[0], wall, bounds[1])):
                    leaves.append(node)
        self.assertTrue(leaves)
        patches = read_leaf_surface_patches(refined, b"", "plate", leaves[0]["depth"], leaves[0]["morton"])
        self.assertEqual(patches["source"]["asset_ref"], refined["asset_ref"])
        self.assertTrue(any(p["dimension"] == 2 and all(v[0] == wall[0] for v in p["vertices_m"])
                            for p in patches["patches"]))

    def test_limits_invalid_recipes_and_rounded_grid_counts(self):
        base = generate_plate_asset(width_m=0.07, depth_m=0.03, thickness_m=0.01, voxel_size_m=0.01)
        self.assertEqual(base["parts"][0]["octree"]["dimensions_cells"], [7, 3, 1])
        for args in ({"width_m": True}, {"width_m": float("inf")}, {"voxel_size_m": 1e-300}):
            with self.assertRaises(WorldError):
                generate_plate_asset(**args)
        for args in ({"width_m": 0}, {"width_m": 0.07}, {"width_m": 0.01, "center_m": [0, 0]},
                     {"width_m": 0.01, "center_m": [True, 0.01]}):
            with self.assertRaises(WorldError):
                set_plate_hole(base, **args)
        derived = set_plate_hole(base, width_m=0.01)
        derived["recipe"]["hole"]["width_m"] = 0.02
        derived["asset_ref"] = _asset_digest(derived)
        with self.assertRaisesRegex(WorldError, "walls differ"):
            validate_voxel_asset(derived)

    def test_saved_dependency_graph_and_incremental_candidate_index_match_full_build(self):
        base = generate_plate_asset()
        initial = set_plate_hole(base, width_m=0.0625)
        previous = initial
        for center in ([0.0625, 0.0625], [0.078125, 0.0546875]):
            stats = {}
            edited = set_plate_hole(previous, width_m=0.029, depth_m=0.021, center_m=center, stats=stats)
            part = edited["parts"][0]
            hole = part["native_geometry"]["hole_bounds_m"]
            baseline = _plate(edited["recipe"], hole)
            self.assertEqual(edited, baseline)
            self.assertGreater(stats["reused_face_coverage"], 0)
            self.assertGreater(stats["restored_cells"], 0)
            graph = ParameterDependencyGraph.from_dict(edited["recipe"]["dependency_graph"])
            self.assertEqual(graph.value("hole_x_min_m"), hole["min"][0])
            receipt = plate_hole_changes(previous, edited)
            self.assertEqual({g["geometry_id"] for g in receipt["affected_geometry"]},
                             {"plate_cap_openings", "plate_hole_walls"})
            changes = receipt["octree_record_changes"]
            self.assertGreater(changes["total"], 0)
            self.assertEqual(changes["before_asset_ref"], previous["asset_ref"])
            self.assertEqual(plate_hole_changes(edited, edited)["value_changes"], {})
            previous = edited
