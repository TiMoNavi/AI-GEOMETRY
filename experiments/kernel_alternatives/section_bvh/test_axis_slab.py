"""Conservative source candidate checks against the unfiltered triangle kernel."""

import math
import unittest
from unittest.mock import Mock

from trial import bvh_candidates
from angrid.core.rotation import IDENTITY
from angrid.geometry.assets.surface_bvh import SurfaceBVH
from angrid.geometry.queries.geometry_sections import measure_triangle_mesh_section


class AxisSlabTests(unittest.TestCase):
    def test_tolerance_boundary_signed_permutation_and_tangent_anchor(self):
        tolerance = 1 / 64
        offsets = [-2, -1, math.nextafter(-tolerance, -math.inf), -tolerance,
                   math.nextafter(-tolerance, math.inf), 0,
                   math.nextafter(tolerance, -math.inf), tolerance, math.nextafter(tolerance, math.inf), 1, 2]
        mesh = [[[x, 0, 0], [x, 1, 0], [x, 0, 1]] for x in offsets]
        source = Mock()
        source.read_surface_bvh.return_value = SurfaceBVH(mesh)
        origin = [0, .25, .5]
        part = {"part_id": "sheet", "surface_evidence": {"candidate_coverage": "conservative"},
                "indexed_surface_face_count": len(mesh), "triangle_count": len(mesh), "octree": {"origin_m": origin}}
        expected = {i for i, x in enumerate(offsets) if abs(x) <= tolerance}
        for axes, n, shift, point in (
                (IDENTITY, [1, 0, 0], [0, 0, 0], [0, 1e18, 0]),
                ([2, -1, 3], [0, -1e-300, 0], [0, 1e12, 4], [1e18, 1e12, 0])):
            ids, stats = bvh_candidates(source, part, point, n, tolerance_m=tolerance,
                                        rotation_axes=axes, translation_m=shift)
            self.assertEqual(stats["search_method"], "source_bvh_axis")
            self.assertTrue(expected <= set(ids))
            options = dict(rotation_axes=axes, translation_m=shift, tolerance_m=tolerance,
                           mesh_origin=origin, closed_mesh=False, volume_classifiable=False)
            reference = measure_triangle_mesh_section(mesh, list(range(len(mesh))), point, n,
                                                      source_complete=True, **options)
            narrowed = measure_triangle_mesh_section([mesh[i] for i in ids], ids, point, n,
                                                     section_candidates_complete=True, **options)
            self.assertEqual(set(reference["coplanar_face_ids"]), expected)
            self.assertEqual(narrowed["coplanar_face_ids"], reference["coplanar_face_ids"])
            self.assertEqual(narrowed["intersected_face_ids"], reference["intersected_face_ids"])


if __name__ == "__main__":
    unittest.main()
