import itertools
import math
import unittest

import numpy as np

from angrid.geometry.spatial.surface_patches import clip_surface_patches, clip_triangle_to_box
from angrid.core.errors import WorldError


LOWER = (0, 0, 0)
UPPER = (1, 1, 1)


class SurfacePatchTests(unittest.TestCase):
    def test_inside_preserves_winding_and_canonical_start(self):
        triangle = [[.2, .1, .3], [.7, .1, .3], [.3, .6, .3]]
        for i in range(3):
            patch = clip_triangle_to_box(triangle[i:] + triangle[:i], LOWER, UPPER)
            self.assertEqual(patch, {"dimension": 2, "vertices_m": triangle,
                                     "normal": [0, 0, 1], "source_degenerate": False})
        reverse = clip_triangle_to_box(triangle[::-1], LOWER, UPPER)
        self.assertEqual(reverse["vertices_m"], [triangle[0], triangle[2], triangle[1]])
        self.assertEqual(reverse["normal"], [0, 0, -1])

    def test_partial_triangle_on_box_face(self):
        triangle = [(-1, -1, 0), (4, -1, 0), (-1, 4, 0)]
        patch = clip_triangle_to_box(triangle, LOWER, UPPER)
        self.assertEqual(patch["dimension"], 2)
        self.assertEqual(patch["vertices_m"], [[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0]])

    def test_several_clipping_planes_keep_oblique_winding(self):
        # x+y+z = 1.5 intersects the unit cube in a hexagon.
        triangle = [[-2, -2, 5.5], [5.5, -2, -2], [-2, 5.5, -2]]
        patch = clip_triangle_to_box(triangle, LOWER, UPPER)
        self.assertEqual(patch["dimension"], 2)
        self.assertEqual(sorted(map(tuple, patch["vertices_m"])), sorted(itertools.permutations([0, .5, 1])))
        vertices = np.array(patch["vertices_m"])
        for i in range(len(vertices)):
            a, b, c = vertices[[i - 2, i - 1, i]]
            self.assertGreater(np.dot(np.cross(b - a, c - a), patch["normal"]), 0)

    def test_edge_and_corner_contact_keep_source_normal(self):
        edge = clip_triangle_to_box([(0, -1, .5), (0, 2, .5), (-2, 1, .5)], LOWER, UPPER)
        self.assertEqual(edge["dimension"], 1)
        self.assertEqual(edge["vertices_m"], [[0, 0, .5], [0, 1, .5]])
        self.assertEqual(edge["normal"], [0, 0, 1])
        corner = clip_triangle_to_box([(-1, 1, .5), (1, -1, .5), (-1, -1, .5)], LOWER, UPPER)
        self.assertEqual(corner["dimension"], 0)
        self.assertEqual(corner["vertices_m"], [[0, 0, .5]])
        self.assertFalse(corner["source_degenerate"])

    def test_disjoint_tangent_and_small_patch_are_distinct(self):
        d = math.ulp(1.0)
        for offset, dimension in [(-d, None), (0, 0), (d, 2)]:
            triangle = [(-1, 1 + offset, .5), (1, -1 + offset, .5), (-1, -1, .5)]
            result = clip_triangle_to_box(triangle, LOWER, UPPER)
            if dimension is None:
                self.assertIsNone(result)
            else:
                self.assertEqual(result["dimension"], dimension)
        outside = math.nextafter(0.0, -math.inf)
        self.assertIsNone(clip_triangle_to_box([(outside, 0, 0), (outside, 0, 1),
                                                 (outside, 1, 0)], LOWER, UPPER))

    def test_degenerate_sources(self):
        cases = [
            ([(.5, .5, .5)] * 3, 0, [[.5, .5, .5]]),
            ([(-1, .75, .75), (2, .75, .75), (2, .75, .75)], 1, [[0, .75, .75], [1, .75, .75]]),
            ([(1, 1, 1), (-2, -2, -2), (.5, .5, .5)], 1, [[0, 0, 0], [1, 1, 1]]),
        ]
        for triangle, dimension, vertices in cases:
            patch = clip_triangle_to_box(triangle, LOWER, UPPER)
            self.assertEqual(patch["dimension"], dimension)
            self.assertEqual(patch["vertices_m"], vertices)
            self.assertTrue(patch["source_degenerate"])
            self.assertIsNone(patch["normal"])

    def test_normal_and_dimension_at_tiny_and_huge_scales(self):
        for width in [1e-250, 1e250]:
            triangle = [(0, 0, 0), (width, 0, 0), (0, width, 0)]
            patch = clip_triangle_to_box(triangle, LOWER, (width,) * 3)
            self.assertEqual(patch["dimension"], 2)
            self.assertEqual(patch["normal"], [0, 0, 1])

    def test_each_side_of_shared_plane_receives_its_contact(self):
        on_plane = [(1, 0, 0), (1, 1, 0), (1, 0, 1)]
        self.assertEqual(clip_triangle_to_box(on_plane, LOWER, UPPER),
                         clip_triangle_to_box(on_plane, (1, 0, 0), (2, 1, 1)))

    def test_batch_rejects_disjoint_and_keeps_coincident_source_identity(self):
        inside = [[0, 0, .5], [1, 0, .5], [0, 1, .5]]
        outside = [[-1, -1, 0]] * 3
        patches = clip_surface_patches(np.array([7, 5, 3]), np.array([inside, outside, inside]), LOWER, UPPER)
        self.assertEqual([p["face_id"] for p in patches], [3, 7])
        self.assertEqual(patches[0]["vertices_m"], patches[1]["vertices_m"])
        self.assertEqual(clip_surface_patches([], [], LOWER, UPPER), [])

    def test_invalid_inputs(self):
        triangle = [[0, 0, 0], [0, 1, 0], [1, 0, 0]]
        for invalid in [None, [], [None] * 3, [[0, 0]] * 3, [[math.nan, 0, 0]] * 3]:
            with self.assertRaises(WorldError):
                clip_triangle_to_box(invalid, LOWER, UPPER)
        for upper in [(0, 1, 1), (-1, 2, 3), (1, True, 3), (1, 2, math.inf)]:
            with self.assertRaises(WorldError):
                clip_triangle_to_box(triangle, LOWER, upper)
        for ids, triangles in [([1], []), ([], [triangle]), ([1, 1], [triangle] * 2),
                               ([True], [triangle]), ([-1], [triangle])]:
            with self.assertRaises(WorldError):
                clip_surface_patches(ids, triangles, LOWER, UPPER)
