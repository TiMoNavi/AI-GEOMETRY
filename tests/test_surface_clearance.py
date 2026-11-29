from fractions import Fraction
import math
import unittest
from unittest.mock import Mock

import trimesh

from angrid.geometry.assets.native_geometry import generate_plate_asset
from angrid.geometry.queries.geometry_relations import query_entity_relation
from angrid.geometry.queries.scene_distance import query_scene_distance
from angrid.geometry.queries.queries import query_cube_clearance
from angrid.core.rotation import axis_angle_rotation
from angrid.geometry.queries.surface_topology import query_surface_topology
from angrid.geometry.queries.surface_clearance import query_surface_clearance
from angrid.geometry.spatial.primitives import _triangle_pair
from tests.test_geometry_point import import_mesh
from tests.test_geometry_relations import world_with_cubes


class SourceSurfaceClearanceTests(unittest.TestCase):
    def test_45_degree_cube_and_octree_do_not_fill_their_world_bounding_box(self):
        point = [.65, 1.31, .5]
        original = world_with_cubes([0, 0, 0], [point[0], point[1], 0])
        original.update(format_version=5, cell_size_m=1)
        original["entities"][0]["rotation_axes"] = axis_angle_rotation("z", 45)
        expected = (point[0] + point[1]) / math.sqrt(2) - 1
        # Candidate AABBs overlap even though the second cube lies beyond the
        # first cube's sloped x+y=sqrt(2) face.
        result = query_cube_clearance(original, "a", point)
        self.assertEqual(result["verdict"], "outside")
        self.assertAlmostEqual(result["exact_distance_m"], expected)
        self.assertAlmostEqual(query_cube_clearance(original, "a", [0, .7, .5])["exact_distance_m"],
                               -.7 / math.sqrt(2))
        asset = generate_plate_asset(width_m=1, depth_m=1, thickness_m=1, voxel_size_m=.25)
        for model in (False, True):
            with self.subTest(model=model):
                world = {**original, "entities": [dict(e) for e in original["entities"]]}
                assets = {}
                if model:
                    world["entities"][0].update(geometry_ref=asset["asset_ref"], local_bounds_m=asset["voxel_bounds_m"])
                    assets[asset["asset_ref"]] = asset
                single = {**world, "entities": world["entities"][:1]}
                scene = query_scene_distance(single, point, geometry_assets=assets)
                self.assertAlmostEqual(scene["interval_m"][1], expected)
                for query in (query_entity_relation, query_surface_clearance):
                    result = query(world, "a", "b", geometry_assets=assets)
                    self.assertAlmostEqual(result["distance_interval_m"][0], expected)
                    self.assertAlmostEqual(result["distance_interval_m"][1], expected)
                topology = query_surface_topology(world, "a", "b", geometry_assets=assets)
                self.assertEqual(topology["solid_relation"], "disjoint")

    def test_one_rotated_instance_reports_world_witnesses_and_local_cell_addresses(self):
        asset = generate_plate_asset(width_m=1, depth_m=.5, thickness_m=.25, voxel_size_m=.25)
        world = world_with_cubes([0, 0, 0], [0, 0, -2])
        world["format_version"] = 4
        world["entities"][0].update(rotation_axes=[3, 2, -1], geometry_ref=asset["asset_ref"],
                                    local_bounds_m=asset["voxel_bounds_m"])
        assets = {asset["asset_ref"]: asset}
        occupied = query_entity_relation(world, "a", "b", geometry_assets=assets)
        surface = query_surface_clearance(world, "a", "b", geometry_assets=assets)
        self.assertEqual(occupied["distance_interval_m"], [.75, .75])
        self.assertEqual(surface["distance_interval_m"], [.75, .75])
        self.assertEqual([p[2] for p in surface["evidence"]["points_m"]], [-1, -1.75])
        point = query_scene_distance(world, [.125, .125, -.875], geometry_assets=assets)
        leaf = point["evidence"]["witness_cell"]
        self.assertEqual(point["interval_m"], [0, 0])
        self.assertEqual((leaf["depth"], leaf["morton"]), (2, 9))  # local x=3, y=z=0
        self.assertEqual(leaf["corner_m"], [0, 0, -1])

    def test_native_pair_measures_saved_surfaces_without_a_glb_loader(self):
        asset = generate_plate_asset(voxel_size_m=.125)
        world = world_with_cubes([0, 0, 0], [0, 0, .078125])
        world["format_version"] = 2
        for entity in world["entities"]:
            entity.update(geometry_ref=asset["asset_ref"], local_bounds_m=asset["voxel_bounds_m"])
        result = query_surface_clearance(world, "a", "b", geometry_assets={asset["asset_ref"]: asset})
        self.assertTrue(result["distance_exact"])
        self.assertEqual(result["distance_interval_m"], [.0625, .0625])
        self.assertEqual(result["surface_origins"], {asset["asset_ref"]: "angrid_native"})

    def test_triangle_interiors_intersect_and_collapsed_edges_have_distance(self):
        def triangle(vertices):
            return tuple(tuple(map(Fraction, vertex)) for vertex in vertices)

        flat = triangle([(-2, -2, 0), (2, -2, 0), (0, 2, 0)])
        crossing = triangle([(0, 0, -1), (0, 0, 1), (0, 3, 1)])
        self.assertEqual(_triangle_pair(flat, crossing)[0], 0)
        x = triangle([(-1, 0, 0), (1, 0, 0), (1, 0, 0)])
        y = triangle([(0, -1, 1), (0, 1, 1), (0, 1, 1)])
        self.assertEqual(_triangle_pair(x, y), (1, (0, 0, 0), (0, 0, 1)))

    def test_small_cube_inside_an_imported_box_has_positive_surface_distance(self):
        asset, raw, part = import_mesh(trimesh.creation.box(extents=[2, 2, 2]), voxel_size_m=1)
        world = world_with_cubes([0, 0, 0], [.5, .5, .5])
        world["format_version"] = 2
        world["entities"][0].update(geometry_ref=asset["asset_ref"], local_bounds_m=asset["voxel_bounds_m"])
        load = Mock(return_value=raw)
        resumes = []
        result = query_surface_clearance(
            world, "a", "b", part_a_id=part, geometry_assets={asset["asset_ref"]: asset},
            source_loader=load, query_options={"triangle_budget": 1}, _suspend=resumes.append)
        self.assertIsNotNone(result["next_pair"])
        self.assertEqual(result["triangle_pairs_tested"], 1)
        self.assertEqual(result["stop_reason"], "triangle_budget_reached")
        self.assertLessEqual(result["distance_interval_m"][0], .5)
        self.assertGreaterEqual(result["distance_interval_m"][1], .5)
        final = resumes.pop()(10000, 10000)
        self.assertEqual(final["metric"], "unsigned_minimum_surface_to_surface_distance")
        self.assertTrue(final["distance_exact"])
        self.assertEqual(final["distance_interval_m"], [.5, .5])
        load.assert_called_once_with(asset["asset_ref"])

    def test_two_imported_triangles_use_the_mesh_and_a_far_threshold_uses_only_bounds(self):
        mesh = trimesh.Trimesh(vertices=[[0, 0, 0], [1, 0, 0], [0, 1, 0]],
                               faces=[[0, 1, 2]], process=False)
        asset, raw, _ = import_mesh(mesh, voxel_size_m=.25)
        world = world_with_cubes([0, 0, 0], [0, 7, 0])
        world["format_version"] = 2
        for entity in world["entities"]:
            entity.update(geometry_ref=asset["asset_ref"], local_bounds_m=asset["voxel_bounds_m"])
        load = Mock(return_value=raw)
        args = {"geometry_assets": {asset["asset_ref"]: asset}, "source_loader": load}
        far = query_surface_clearance(world, "a", "b", query_options={"threshold_m": 5}, **args)
        self.assertTrue(far["meets_threshold"])
        self.assertEqual(far["triangle_pairs_tested"], 0)
        load.assert_not_called()
        for threshold, meets in ((7, True), (7.125, False)):
            check = query_surface_clearance(world, "a", "b", query_options={"threshold_m": threshold}, **args)
            self.assertEqual(check["meets_threshold"], meets)
            self.assertEqual(check["distance_interval_m"], [7, 7])
