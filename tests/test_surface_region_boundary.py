import unittest

import numpy as np
import trimesh

from angrid.geometry.queries.surface_region_boundary import inspect_surface_region_boundary
from angrid.core.errors import WorldError


class SurfaceRegionBoundaryTests(unittest.TestCase):
    def test_box_seam_tracks_every_edge_and_its_two_owners(self):
        mesh = trimesh.creation.box()
        ids = np.flatnonzero(mesh.face_normals[:, 2] > .9).tolist()
        result = inspect_surface_region_boundary(mesh, ids)
        self.assertTrue(result["complete"])
        self.assertEqual(result["area_m2"], 1.)
        component, = result["components"]
        self.assertEqual(component["status"], "bounded_patch")
        ring, = component["boundary_loops"]
        vertices = ring["vertex_ids"]
        self.assertEqual(len(vertices), 4)
        self.assertEqual(ring["vertices_m"], mesh.vertices[vertices].tolist())
        for i, edge in enumerate(ring["edges"]):
            a, b = edge["inside_face_id"], edge["outside_face_id"]
            self.assertIn(a, ids)
            self.assertNotIn(b, ids)
            self.assertEqual(set(mesh.faces[a]) & set(mesh.faces[b]), {vertices[i], vertices[(i + 1) % 4]})
        whole = inspect_surface_region_boundary(mesh, list(range(len(mesh.faces))))
        self.assertTrue(whole["complete"])
        self.assertEqual(whole["components"][0]["status"], "closed_shell")
        self.assertEqual(whole["components"][0]["boundary_loops"], [])
        with self.assertRaises(WorldError):
            inspect_surface_region_boundary(mesh, ids + ids)

    def test_touch_at_one_vertex_does_not_join_regions(self):
        mesh = trimesh.creation.icosphere(subdivisions=0)
        seed_vertices = set(mesh.faces[0])
        other = next(i for i, f in enumerate(mesh.faces) if len(seed_vertices.intersection(f)) == 1)
        result = inspect_surface_region_boundary(mesh, [0, other])
        self.assertTrue(result["complete"])
        self.assertEqual(result["component_count"], 2)
        self.assertEqual([len(c["boundary_loops"][0]["edges"]) for c in result["components"]], [3, 3])

    def test_open_sheet_and_three_owner_edge_are_unresolved(self):
        mesh = trimesh.Trimesh(vertices=[[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, -1, 0], [0, 0, 1]],
                               faces=[[0, 1, 2], [1, 0, 3], [0, 1, 4]], process=False)
        result = inspect_surface_region_boundary(mesh, [0, 1, 2])
        self.assertFalse(result["complete"])
        self.assertEqual(result["component_count"], 1)
        self.assertEqual(result["components"][0]["status"], "unresolved")
        reasons = {item["reason"]: item for item in result["issues"]}
        self.assertEqual(reasons["open_source_edge"]["occurrences"], 6)
        self.assertEqual(reasons["nonmanifold_source_edge"]["face_ids"], [0, 1, 2])

        # A single edge-connected patch can still wrap around a vertex twice.
        box = trimesh.creation.box()
        pinched = inspect_surface_region_boundary(box, [0, 1, 3, 4, 7])
        self.assertFalse(pinched["complete"])
        self.assertEqual(pinched["component_count"], 1)
        self.assertEqual(pinched["issues"][0]["reason"], "open_or_branched_seam")
