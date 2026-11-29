from fractions import Fraction
from math import nextafter
import unittest

import trimesh

from angrid.geometry.queries.surface_topology import query_surface_topology
from angrid.geometry.spatial.triangle_contact import triangle_contact
from tests.test_geometry_point import import_mesh
from tests.test_geometry_relations import world_with_cubes


def compare(world, imported=(), **kwargs):
    assets, blobs = {}, {}
    world["format_version"] = 2
    for entity, model in zip(world["entities"], imported):
        if model is None:
            continue
        asset, blob, _ = model
        ref = asset["asset_ref"]
        entity.update(geometry_ref=ref, local_bounds_m=asset["voxel_bounds_m"])
        assets[ref], blobs[ref] = asset, blob
    return query_surface_topology(world, "a", "b", geometry_assets=assets, source_loader=blobs.__getitem__, **kwargs)


class SurfaceTopologyTests(unittest.TestCase):
    def test_zero_clearance_can_have_three_boundary_dimensions_or_shared_interior(self):
        for corner, boundary, solid in (
                ([.25, .25, .25], "point", "touching"), ([.25, .25, 0], "line", "touching"),
                ([.25, 0, 0], "area", "touching"), ([.125, 0, 0], "area", "overlap"),
                ([nextafter(.25, 1), 0, 0], "disjoint", "disjoint")):
            with self.subTest(corner=corner):
                res = compare(world_with_cubes([0] * 3, corner))
                self.assertEqual((res["boundary_relation"], res["solid_relation"]), (boundary, solid))
                self.assertEqual(res["interiors_overlap"], solid == "overlap")

    def test_closed_cavity_changes_containment_and_shell_representatives_check_both_sides(self):
        outer = trimesh.creation.box(extents=[4] * 3)
        inner = trimesh.creation.box(extents=[2] * 3)
        model = import_mesh(trimesh.util.concatenate([inner, outer]), voxel_size_m=1)
        for corner, classification in (([1.5] * 3, "disjoint"), ([.25] * 3, "b_within_a")):
            res = compare(world_with_cubes([0] * 3, corner), [model])
            self.assertEqual(res["boundary_relation"], "disjoint")
            self.assertEqual(res["solid_relation"], classification)
            self.assertEqual(res["solid_reason"], "disjoint_boundaries_shell_parity")
            self.assertEqual(len(res["shell_sides"]["a_in_b"]), 2)

    def test_diagonal_face_tangency_of_tetrahedra_despite_overlapping_bounds(self):
        face = [[1, 0, 0], [0, 1, 0], [0, 0, 1]]
        models = [import_mesh(trimesh.convex.convex_hull(face + [apex]), voxel_size_m=1)
                  for apex in ([0, 0, 0], [1, 1, 1])]
        res = compare(world_with_cubes([0] * 3, [0] * 3), models)
        self.assertEqual((res["boundary_relation"], res["solid_relation"]), ("area", "touching"))
        self.assertEqual(res["solid_reason"], "separating_support_plane")

    def test_inner_tangent_vertex_preserves_whole_solid_containment(self):
        octahedron = trimesh.convex.convex_hull([[.5, 0, 0], [-.5, 0, 0], [0, .5, 0],
                                                [0, -.5, 0], [0, 0, .5], [0, 0, -.5]])
        inner = import_mesh(octahedron, voxel_size_m=.5)
        outer = import_mesh(trimesh.creation.box(extents=[2] * 3), voxel_size_m=1)
        high = inner[0]["parts"][0]["bounds_m"]["max"][2]
        res = compare(world_with_cubes([.5, .5, 2 - high], [0] * 3), [inner, outer])
        self.assertEqual(res["boundary_relation"], "point")
        self.assertEqual(res["solid_relation"], "a_within_b")
        self.assertEqual(res["solid_reason"], "closed_halfspace_containment")

    def test_disconnected_assembly_keeps_the_gap_between_its_parts(self):
        left = trimesh.creation.box(extents=[1] * 3)
        right = left.copy()
        right.apply_translation([2, 0, 0])
        model = import_mesh(trimesh.Scene([left, right]), voxel_size_m=1)
        for x, relation in ((.25, "b_within_a"), (1, "touching"), (1.25, "disjoint")):
            res = compare(world_with_cubes([0] * 3, [x, .25, .25]), [model])
            self.assertEqual(res["solid_relation"], relation)

    def test_budget_keeps_dimension_uncertain_until_all_candidate_pairs_resolved(self):
        resumes = []
        world = world_with_cubes([0] * 3, [.25, 0, 0])
        first = compare(world, query_options={"triangle_budget": 3}, _suspend=resumes.append)
        self.assertFalse(first["boundary_complete"])
        self.assertEqual(first["boundary_relation"], "undetermined")
        final = resumes.pop()(100, 1000)
        self.assertEqual(final["solid_relation"], "touching")
        self.assertEqual(final["boundary_relation"], "area")
        self.assertEqual(final["candidate_pairs_checked"], compare(world)["candidate_pairs_checked"])

    def test_open_mesh_preserves_surface_evidence_without_inventing_material(self):
        triangle = trimesh.Trimesh(vertices=[[0, 0, 0], [1, 0, 0], [0, 1, 0]], faces=[[0, 1, 2]])
        model = import_mesh(triangle, voxel_size_m=1)
        res = compare(world_with_cubes([0] * 3, [0] * 3), [model, model])
        self.assertEqual(res["boundary_relation"], "area")
        self.assertEqual(res["solid_relation"], "undetermined")
        self.assertIsNone(res["interiors_overlap"])

    def test_transverse_witness_and_degenerate_source_segments(self):
        def tri(points):
            return tuple(tuple(map(Fraction, p)) for p in points)
        flat = tri([[-2, -2, 0], [2, -2, 0], [0, 2, 0]])
        crossing = tri([[0, 0, -1], [0, 0, 1], [0, 3, 1]])
        dim, points, transverse = triangle_contact(flat, crossing)
        self.assertEqual(dim, 1)
        self.assertTrue(transverse)
        self.assertEqual(len(points), 2)
        first = tri([[0, 0, 0], [1, 0, 0], [2, 0, 0]])
        second = tri([[1, 0, 0], [3, 0, 0], [4, 0, 0]])
        self.assertEqual(triangle_contact(first, second), (1, [(1, 0, 0), (2, 0, 0)], False))
