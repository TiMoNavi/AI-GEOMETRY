from itertools import product
import math
import unittest

import numpy as np
import trimesh

from angrid.geometry.editing.mesh_partition import partition_mesh
from angrid.core.errors import WorldError


def l_shaped_prism():
    # A 3-by-3 square missing its upper-right 2-by-2 corner.
    ring = [(0, 0), (3, 0), (3, 1), (1, 1), (1, 3), (0, 3)]
    vertices = [(x, y, z) for z in (0, 2) for x, y in ring]
    base = [(0, 1, 2), (0, 2, 3), (0, 3, 4), (0, 4, 5)]
    faces = [triangle[::-1] for triangle in base]
    faces.extend(tuple(i + 6 for i in triangle) for triangle in base)
    for i in range(6):
        j = (i + 1) % 6
        faces.extend(((i, j, j + 6), (i, j + 6, i + 6)))
    return trimesh.Trimesh(vertices=vertices, faces=faces, process=False)


class MeshPartitionTests(unittest.TestCase):
    def check_caps(self, source, negative, positive, report):
        normal = np.array(report["plane_normal"])
        point = np.array(report["plane_point_m"])
        caps = []
        for name, mesh, orientation in (("negative", negative, 1), ("positive", positive, -1)):
            self.assertTrue(mesh.is_watertight)
            self.assertTrue(mesh.is_winding_consistent)
            labels = report[name]["source_face_ids"]
            cap_ids = report[name]["cap_face_ids"]
            self.assertEqual(len(labels), len(mesh.faces))
            self.assertEqual([i for i, fid in enumerate(labels) if fid is None], cap_ids)
            self.assertTrue(all(0 <= fid < len(source.faces) for fid in labels if fid is not None))
            triangles = mesh.triangles[cap_ids]
            self.assertLess(np.max(np.abs((triangles - point) @ normal)), 1e-9)
            np.testing.assert_allclose(mesh.face_normals[cap_ids] @ normal, orientation)
            self.assertAlmostEqual(mesh.area_faces[cap_ids].sum(), report["cap_area_m2"])
            caps.append([frozenset(map(tuple, tri)) for tri in triangles])
        self.assertEqual(caps[0], caps[1])
        self.assertAlmostEqual(negative.volume + positive.volume, source.volume)
        self.assertAlmostEqual(negative.area + positive.area, source.area + 2 * report["cap_area_m2"])

    def test_oblique_sphere_with_a_second_cut_on_both_meshes(self):
        sphere = trimesh.creation.icosphere(subdivisions=2)
        vertices_before = sphere.vertices.copy()
        pieces = partition_mesh(sphere, [.02, .03, 0], [1, .1, -.2])
        self.check_caps(sphere, *pieces)
        self.assertEqual(pieces[2]["loop_count"], 1)
        volumes = []
        for mesh in pieces[:2]:
            negative, positive, report = partition_mesh(mesh, [0, 0, .125], [0, 0, 1])
            self.check_caps(mesh, negative, positive, report)
            volumes.extend((negative.volume, positive.volume))
        self.assertAlmostEqual(math.fsum(volumes), sphere.volume)
        np.testing.assert_array_equal(sphere.vertices, vertices_before)

    def test_equator_through_existing_vertices_and_edges(self):
        sphere = trimesh.creation.icosphere(subdivisions=2)
        negative, positive, report = partition_mesh(sphere, [0, 0, 0], [0, 0, -3])
        self.check_caps(sphere, negative, positive, report)
        self.assertAlmostEqual(negative.volume, positive.volume)
        self.assertGreaterEqual(negative.bounds[0][2], 0)
        self.assertLessEqual(positive.bounds[1][2], 0)

    def test_incomplete_candidates_fall_back_without_losing_seam_faces(self):
        sphere = trimesh.creation.icosphere(subdivisions=1)
        plane = ([0, 0, .125], [0, 0, 1])
        reference = partition_mesh(sphere, *plane)
        negative, positive, report = partition_mesh(sphere, *plane, candidate_face_ids=[])
        self.assertEqual(report["fallback_reason"], "excluded_faces_reached_plane")
        self.assertEqual(report["candidate_triangle_count"], len(sphere.faces))
        for expected, actual in zip(reference[:2], (negative, positive)):
            np.testing.assert_array_equal(actual.triangles, expected.triangles)

    def test_concave_section_preserves_the_empty_corner(self):
        prism = l_shaped_prism()
        negative, positive, report = partition_mesh(prism, [0, 0, .75], [0, 0, 1])
        self.check_caps(prism, negative, positive, report)
        self.assertEqual(report["cap_area_m2"], 5)
        self.assertEqual(report["negative_volume_m3"], 3.75)
        cap_centers = negative.triangles_center[report["negative"]["cap_face_ids"]]
        self.assertFalse(np.any((cap_centers[:, 0] > 1) & (cap_centers[:, 1] > 1)))

    def test_cavity_and_deeper_material_island_are_triangulated_by_nesting(self):
        outer, cavity, island = (trimesh.creation.box(extents=[width] * 3) for width in (4, 2, 1))
        cavity.invert()
        nested = trimesh.util.concatenate((outer, cavity, island))
        negative, positive, report = partition_mesh(nested, [0, 0, 0], [0, 0, 1])
        self.check_caps(nested, negative, positive, report)
        self.assertEqual(report["loop_count"], 3)
        self.assertAlmostEqual(report["cap_area_m2"], 16 - 4 + 1)
        self.assertAlmostEqual(positive.volume, (64 - 8 + 1) / 2)

        # The importer classifies nested shells by parity even when every shell
        # came from an independently outward-wound mesh.
        cavity.invert()
        same_winding = trimesh.util.concatenate((outer, cavity, island))
        left, right, reoriented = partition_mesh(same_winding, [0, 0, 0], [0, 0, 1])
        self.assertAlmostEqual(reoriented["source_volume_m3"], 64 - 8 + 1)
        self.assertAlmostEqual(left.volume + right.volume, 64 - 8 + 1)

    def test_disjoint_contours_do_not_bridge_the_gap(self):
        boxes = []
        for x, y in product((-1, 1), repeat=2):
            box = trimesh.creation.box()
            box.apply_translation([x, y, 0])
            boxes.append(box)
        source = trimesh.util.concatenate(boxes)
        negative, positive, report = partition_mesh(source, [1e8, -1e8, 0], [0, 0, 1])
        self.check_caps(source, negative, positive, report)
        self.assertEqual(report["loop_count"], 4)
        self.assertEqual(report["cap_area_m2"], 4)

    def test_unverified_surface_or_noncutting_plane_fails_explicitly(self):
        cube = trimesh.creation.box()
        opened = cube.copy()
        opened.update_faces(np.arange(len(opened.faces) - 1))
        for mesh, point, normal in ((opened, [0, 0, 0], [0, 0, 1]),
                                    (cube, [0, 0, 4], [0, 0, 1]),
                                    (cube, [0, 0, .5], [0, 0, 1]),
                                    (cube, [0, 0, 0], [0, 0, 0])):
            with self.subTest(point=point, normal=normal), self.assertRaises(WorldError):
                partition_mesh(mesh, point, normal)
