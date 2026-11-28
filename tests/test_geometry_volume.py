from copy import deepcopy
from fractions import Fraction
import math
import unittest
from unittest.mock import patch

import trimesh

from angrid.geometry.queries.geometry_volume import measure_asset_volume
from angrid.application.session import Session
from angrid.geometry.io.glb_voxelization import voxelize_glb
from angrid.geometry.editing.refinement import refine_region
from angrid.core.errors import WorldError
from tests.test_geometry_relations import world_with_cubes


def _source(*meshes):
    scene = trimesh.Scene()
    for i, mesh in enumerate(meshes):
        scene.add_geometry(mesh, node_name=f"p{i}")
    raw = scene.export(file_type="glb")
    return voxelize_glb(raw, .5), raw


class GeometryVolumeTests(unittest.TestCase):
    def test_public_volume_for_lattice_cube_and_official_mesh_at_a_snapshot(self):
        world = world_with_cubes([0, 0, 0], [1, 0, 0])
        session = Session(world)
        self.addCleanup(session.close)
        response = session.invoke("geometry-measure-volume", {"entity_id": "a"})
        self.assertEqual(response["status"], "ok", response)
        cube = response["result"]
        self.assertEqual(cube["geometry_basis"], "analytic_cube")
        self.assertEqual(cube["status"], "measured")
        self.assertEqual(cube["volume_m3"], world["cell_size_m"] ** 3)

        imported = session.invoke("import_model", {"source_path": "GLTF/AI_Geometry_Input.glb",
                                  "voxel_size_m": .25, "part_ids": ["A001"]},
                                  expected_revision=session.revision)
        self.assertEqual(imported["status"], "ok", imported)
        placed = session.invoke("instantiate_geometry_asset", {
            "asset_ref": imported["result"]["asset_ref"], "base_version": session.world["version"],
            "entity_id": "ball", "translation_m": [4., -2., 1.]}, expected_revision=session.revision)
        self.assertEqual(placed["status"], "ok", placed)
        args = {"branch": "main", "step": 1, "entity_id": "ball", "part_id": "A001"}
        response = session.invoke("geometry-measure-volume", args)
        self.assertEqual(response["status"], "ok", response)
        ball = response["result"]
        self.assertEqual(ball["step"], 1)
        self.assertEqual(ball["parts"][0]["source_triangle_count"], 16128)
        self.assertAlmostEqual(ball["volume_m3"], 4.184582186970585)
        self.assertLess(abs(ball["volume_m3"] / (4 * math.pi / 3) - 1), .003)
        cells = session.invoke("geometry-measure-volume", {**args, "method": "octree_bounds"})
        self.assertEqual(cells["status"], "ok", cells)
        self.assertLess(cells["result"]["lower_bound_m3"], ball["volume_m3"])
        self.assertGreater(cells["result"]["upper_bound_m3"], ball["volume_m3"])

    def test_nested_shells_ignore_orientation_and_subtract_cavities(self):
        outer = trimesh.creation.box(extents=[4., 4., 4.])
        cavity = trimesh.creation.box(extents=[2., 2., 2.])
        island = trimesh.creation.box()
        island.invert()
        asset, source = _source(trimesh.util.concatenate([outer, cavity, island]))
        result = measure_asset_volume(asset, source)
        self.assertEqual(result["volume_m3"], 64 - 8 + 1)
        self.assertEqual(result["parts"][0]["shell_count"], 3)

    def test_overlapping_parts_are_counted_once_with_one_glb_parse(self):
        a, b = trimesh.creation.box(), trimesh.creation.box()
        b.apply_translation([.5, .5, 0])
        asset, source = _source(a, b)
        with patch("trimesh.load_scene", wraps=trimesh.load_scene) as loader:
            result = measure_asset_volume(asset, source)
        self.assertEqual(loader.call_count, 1)
        self.assertEqual(result["volume_m3"], 1.75)
        self.assertEqual(measure_asset_volume(asset, source, part_id="p1")["volume_m3"], 1.)

    def test_arbitrary_overlapping_meshes_return_a_material_union_interval(self):
        left = trimesh.creation.icosphere(subdivisions=1)
        right = left.copy()
        right.apply_translation([.125, .125, .125])
        asset, source = _source(left, right)
        result = measure_asset_volume(asset, source)
        self.assertEqual(result["status"], "bounded")
        self.assertIsNone(result["volume_m3"])
        self.assertLess(result["lower_bound_m3"], result["upper_bound_m3"])
        self.assertGreaterEqual(result["lower_bound_m3"], result["parts"][0]["lower_bound_m3"])

    def test_outward_rounding_encloses_unrepresentable_tetrahedron_volume(self):
        tetra = trimesh.Trimesh(vertices=[[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]],
                                faces=[[0, 2, 1], [0, 1, 3], [0, 3, 2], [1, 2, 3]], process=False)
        asset, source = _source(tetra)
        result = measure_asset_volume(asset, source)
        self.assertEqual(result["status"], "measured")
        self.assertLess(result["lower_bound_m3"], Fraction(1, 6))
        self.assertGreater(result["upper_bound_m3"], Fraction(1, 6))
        self.assertEqual(result["upper_bound_m3"], math.nextafter(result["lower_bound_m3"], math.inf))

    def test_open_mesh_and_legacy_uncertified_cells_keep_unknown_volume(self):
        sheet = trimesh.Trimesh(vertices=[[0., 0., 0.], [1., 0., 0.], [0., 1., 0.]],
                                faces=[[0, 1, 2]], process=False)
        asset, source = _source(sheet)
        for method in ("octree_bounds", "source_mesh"):
            result = measure_asset_volume(asset, source, method=method)
            self.assertEqual(result["status"], "unknown")
            self.assertIsNone(result["volume_m3"])
            self.assertIsNone(result["upper_bound_m3"])
        legacy, _ = _source(trimesh.creation.box())
        legacy = deepcopy(legacy)
        del legacy["parts"][0]["solid_topology"]
        self.assertEqual(measure_asset_volume(legacy, method="octree_bounds")["status"], "unknown")

    def test_refined_mixed_depth_tree_tightens_both_bounds_without_source_access(self):
        asset, source = _source(trimesh.creation.box(extents=[2., 2., 2.]))
        coarse = measure_asset_volume(asset, method="octree_bounds")
        refined, report = refine_region(asset, source, "p0", [[0., .5, .5], [.25, 1., 1.]],
                                        target_cell_size_m=.125, max_child_tests=10000)
        self.assertTrue(report["met_surface_resolution"])
        fine = measure_asset_volume(refined, method="octree_bounds")
        self.assertLessEqual(fine["lower_bound_m3"], 8)
        self.assertGreaterEqual(fine["upper_bound_m3"], 8)
        self.assertGreater(fine["lower_bound_m3"], coarse["lower_bound_m3"])
        self.assertLess(fine["upper_bound_m3"], coarse["upper_bound_m3"])

    def test_source_hash_and_selection_are_checked(self):
        asset, source = _source(trimesh.creation.box())
        with self.assertRaisesRegex(WorldError, "do not match"):
            measure_asset_volume(asset, source + b"x")
        with self.assertRaisesRegex(WorldError, "unknown part_id"):
            measure_asset_volume(asset, source, part_id="missing")


if __name__ == "__main__":
    unittest.main()
