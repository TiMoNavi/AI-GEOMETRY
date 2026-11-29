from itertools import product
import unittest
from unittest.mock import patch

import numpy as np
import trimesh

from angrid.core.errors import WorldError
from angrid.geometry.io import glb_voxelization as importer


def enumerated_cover(mesh, pitch, depth, surface):
    vertices, faces, originals = trimesh.remesh.subdivide_to_size(
        mesh.vertices, mesh.faces, max_edge=pitch / 2, max_iter=depth, return_index=True)
    origin = surface.transform[:3, 3]
    scale = max(1., np.max(np.abs(vertices / pitch)), np.max(np.abs(origin / pitch)))
    guard = 16 * np.finfo(float).eps * scale
    refs = {}
    for indices, face_id in zip(faces, originals):
        triangle = vertices[indices]
        low = (triangle.min(axis=0) - origin) / pitch - .5 - guard
        high = (triangle.max(axis=0) - origin) / pitch + .5 + guard
        lo = np.ceil(np.nextafter(low, -np.inf)).astype(int)
        hi = np.floor(np.nextafter(high, np.inf)).astype(int)
        for cell in product(*(range(a, b + 1) for a, b in zip(lo, hi))):
            refs.setdefault(cell, set()).add(int(face_id))
    return refs


class SurfaceReferenceTests(unittest.TestCase):
    def test_cell_to_face_sets_match_scalar_cover_across_batch_boundaries(self):
        overlapping = trimesh.Trimesh(vertices=[[-.25, -.75, .25], [1.25, -.75, .25], [.25, .75, .25]],
                                      faces=[[0, 1, 2], [0, 2, 1]], process=False)
        rotated = trimesh.creation.box(extents=[1.8, .9, .2])
        rotated.apply_transform(trimesh.transformations.rotation_matrix(.532, [1, 2, 3]))
        rotated.apply_translation([1001.125, -82.375, .0625])
        for mesh in (overlapping, rotated, trimesh.creation.icosphere(subdivisions=1)):
            for pitch in (.5, .25):
                _, _, depth = importer._voxelization_budget(mesh, pitch, "example")
                surface = mesh.voxelized(pitch, max_iter=depth)
                expected = enumerated_cover(mesh, pitch, depth, surface)
                expected_boundary = set(map(tuple, surface.sparse_indices)) | expected.keys()
                for chunk in (37, 65536):
                    with self.subTest(mesh=mesh, pitch=pitch, chunk=chunk):
                        with (patch.object(importer, "SURFACE_REF_CHUNK_SIZE", chunk),
                              patch.object(trimesh.remesh, "subdivide_to_size",
                                           wraps=trimesh.remesh.subdivide_to_size) as subdivide):
                            boundary, refs, origin = importer._boundary_grid(mesh, pitch, "example", 100_000, depth)
                        subdivide.assert_called_once()
                        np.testing.assert_array_equal(origin, surface.transform[:3, 3])
                        self.assertEqual(boundary, expected_boundary)
                        self.assertEqual(refs, expected)

    def test_reference_budget_counts_unique_cell_face_pairs(self):
        mesh = trimesh.creation.box(extents=[2, 1, .1])
        pitch = .25
        _, _, depth = importer._voxelization_budget(mesh, pitch, "box")
        surface = mesh.voxelized(pitch, max_iter=depth)
        expected = enumerated_cover(mesh, pitch, depth, surface)
        count = sum(map(len, expected.values()))
        with patch.object(importer, "MAX_SURFACE_REFS_PER_ASSET", count):
            self.assertEqual(importer._boundary_grid(mesh, pitch, "box", 100_000, depth)[1], expected)
        with patch.object(importer, "MAX_SURFACE_REFS_PER_ASSET", count - 1):
            with self.assertRaisesRegex(WorldError, "reference limit"):
                importer._boundary_grid(mesh, pitch, "box", 100_000, depth)
        with patch.object(importer, "_surface_face_refs", side_effect=AssertionError("face registration")):
            with self.assertRaisesRegex(WorldError, "surface voxel count"):
                importer._boundary_grid(mesh, pitch, "box", len(surface.sparse_indices) - 1, depth)
