from unittest import TestCase

import numpy as np
import trimesh

from angrid.geometry.io.glb_voxelization import voxelize_glb
from angrid.geometry.editing.region_detachment import detach_region
from angrid.geometry.assets.source_mesh import load_source_part_mesh
from angrid.core.errors import WorldError


def fixture(warped=False, sibling=False, apex_height=2):
    # A watertight elongated octahedron. Its central four-edge loop can be
    # warped while preserving the topology of the protruding region.
    vertices = [[0, 0, apex_height], [0, 0, -2], [1, 0, .5 if warped else 0],
                [0, 1, 0], [-1, 0, 0], [0, -1, 0]]
    rim = [2, 3, 4, 5]
    faces = [[0, i, j] for i, j in zip(rim, rim[1:] + rim[:1])]
    faces += [[1, j, i] for i, j in zip(rim, rim[1:] + rim[:1])]
    scene = trimesh.Scene()
    scene.add_geometry(trimesh.Trimesh(vertices=vertices, faces=faces, process=False), node_name="body")
    if sibling:
        scene.add_geometry(trimesh.creation.box(), node_name="other")
    blob = scene.export(file_type="glb")
    asset = voxelize_glb(blob, .5)
    part = next(p for p in asset["parts"] if p["part_id"] == "body")
    mesh = load_source_part_mesh(blob, asset, part)
    return asset, blob, mesh


class DetachRegionTests(TestCase):
    def test_detach_along_local_seam_preserves_source_exteriors_and_sibling(self):
        asset, blob, mesh = fixture(sibling=True)
        retained, detached, other, report = detach_region(asset, blob, "body", list(range(4)))
        caps = []
        for side, (child, binary, _) in (("retained", retained), ("detached", detached)):
            restored = load_source_part_mesh(binary, child, child["parts"][0])
            original = [i for i in report[side]["source_face_ids"] if i is not None]
            np.testing.assert_array_equal(restored.triangles[:4], mesh.triangles[original])
            caps.append(restored.triangles[report[side]["cap_face_ids"]])
            self.assertTrue(restored.is_volume)
        np.testing.assert_array_equal(caps[0], caps[1][:, ::-1])
        self.assertEqual(report["volume_residual_m3"], 0)
        self.assertEqual(other[0]["parts"][0]["part_id"], "other")

    def test_nonplanar_boundary_requires_explicit_disk(self):
        asset, blob, mesh = fixture(warped=True)
        selection = list(range(4))
        with self.assertRaisesRegex(WorldError, "not exactly planar"):
            detach_region(asset, blob, "body", selection)
        ring = mesh.faces[:4, 1].tolist()
        a, b, c, d = ring
        interface = [[a, b, c], [c, d, a]]
        _, _, _, report = detach_region(asset, blob, "body", selection, interface)
        self.assertEqual(report["interface_basis"], "explicit_triangle_disk")
        for invalid in ([[a, b, c]], [[a, b, c], [a, d, c]], [[a, b, c], [a, b, d]]):
            with self.subTest(invalid=invalid), self.assertRaises(WorldError):
                detach_region(asset, blob, "body", selection, invalid)

    def test_rejects_surface_skins_and_disjoint_regions(self):
        asset, blob, _ = fixture()
        for invalid in ([0], [0, 6], [], list(range(8)), [True, 2], [1, 1]):
            with self.subTest(invalid=invalid), self.assertRaises(WorldError):
                detach_region(asset, blob, "body", invalid)

    def test_plane_over_an_indent_closes_air_and_cannot_split_material(self):
        asset, blob, _ = fixture(apex_height=-1)
        with self.assertRaisesRegex(WorldError, "not a certified single solid"):
            detach_region(asset, blob, "body", list(range(4)))

    def test_only_selected_boss_is_removed_from_a_twin_boss_plate(self):
        cubes = {(0, 0, 0), (1, 0, 0), (2, 0, 0), (0, 0, 1), (2, 0, 1)}
        vertices, faces, selected = [], [], []
        for cube in sorted(cubes):
            box = trimesh.creation.box()
            box.apply_translation(np.asarray(cube) + .5)
            for triangle, normal in zip(box.triangles, box.face_normals):
                if tuple(cube + normal) in cubes:
                    continue
                if cube == (0, 0, 1):
                    selected.append(len(faces))
                faces.append(np.arange(len(vertices), len(vertices) + 3))
                vertices.extend(triangle)
        scene = trimesh.Scene()
        scene.add_geometry(trimesh.Trimesh(vertices=vertices, faces=faces), node_name="body")
        blob = scene.export(file_type="glb")
        source = voxelize_glb(blob, .5)
        _, _, _, report = detach_region(source, blob, "body", selected)
        self.assertEqual(report["detached"]["stored_volume_m3"], 1.)
        self.assertEqual(report["retained"]["stored_volume_m3"], 4.)
