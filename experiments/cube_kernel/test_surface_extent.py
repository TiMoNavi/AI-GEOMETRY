from fractions import Fraction
import unittest

from experiments.cube_kernel.surface_extent import build_extent


class SurfaceClipTests(unittest.TestCase):
    box = ((0, 0, 0), (1, 1, 1))

    def test_empty_and_incomplete(self):
        self.assertTrue(build_extent(self.box, [], complete=True).excludes_axis_plane(self.box, 0, .5))
        self.assertFalse(build_extent(self.box, [], complete=False).excludes_axis_plane(self.box, 0, .5))

    def test_conservative_rounding_and_inclusive_face(self):
        z = Fraction(1, 2)
        triangle = [(0, 0, z), (3, 0, z), (0, 3, z)]
        extent = build_extent(self.box, [triangle], complete=True)
        self.assertEqual(extent.codes, bytes([0, 255, 0, 255, 127, 128]))
        self.assertFalse(extent.excludes_axis_plane(self.box, 2, z))
        self.assertFalse(extent.excludes_axis_plane(self.box, 0, 1))
        self.assertTrue(extent.excludes_axis_plane(self.box, 2, Fraction(129, 255)))

    def test_touches_only_at_corner(self):
        triangle = [(1, 1, 1), (2, 1, 0), (1, 2, 0)]
        extent = build_extent(self.box, [triangle], complete=True)
        self.assertEqual(extent.codes, bytes([255] * 6))
        self.assertFalse(extent.excludes_axis_plane(self.box, 1, 1))
