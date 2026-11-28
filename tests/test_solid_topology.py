import json
import unittest

import trimesh

from angrid.geometry.topology.solid_topology import SolidTopology


class SolidTopologyTests(unittest.TestCase):
    def test_closed_box_and_open_surface_have_explicit_volume_semantics(self):
        box = SolidTopology.from_mesh(trimesh.creation.box())

        self.assertTrue(box.volume_classifiable)
        self.assertEqual(box.classify_clear_point([0, 0, 0]), "solid")
        self.assertEqual(box.classify_clear_point([3, 0, 0]), "empty")
        self.assertEqual(box.summary()["shells"][0]["orientation"], "outward")

        open_mesh = trimesh.Trimesh(
            vertices=[[0, 0, 0], [1, 0, 0], [0, 1, 0]],
            faces=[[0, 1, 2]],
            process=False,
        )
        open_topology = SolidTopology.from_mesh(open_mesh)

        self.assertFalse(open_topology.volume_classifiable)
        self.assertEqual(open_topology.classify_clear_point([0.2, 0.2, 0]), "unknown")
        self.assertEqual(open_topology.reason, "open_or_nonmanifold_edges")

    def test_nested_shells_alternate_solid_and_cavity_independent_of_winding(self):
        outer = trimesh.creation.box(extents=[4, 4, 4])
        cavity = trimesh.creation.box(extents=[2, 2, 2])
        cavity.invert()
        topology = SolidTopology.from_mesh(trimesh.util.concatenate([outer, cavity]))

        self.assertTrue(topology.volume_classifiable)
        self.assertEqual(topology.classify_clear_point([0, 0, 0]), "empty")
        self.assertEqual(topology.classify_clear_point([1.5, 0, 0]), "solid")
        self.assertEqual(topology.classify_clear_point([3, 0, 0]), "empty")
        shells = topology.summary()["shells"]
        self.assertEqual(shells[0]["nesting_depth"], 0)
        self.assertEqual(shells[1]["nesting_depth"], 1)
        self.assertEqual(shells[1]["parent_shell_id"], shells[0]["shell_id"])
        json.dumps(topology.summary())

    def test_disjoint_shells_are_a_union_and_touching_shells_are_unknown(self):
        left = trimesh.creation.box()
        right = trimesh.creation.box()
        right.apply_translation([3, 0, 0])
        disjoint = SolidTopology.from_mesh(trimesh.util.concatenate([left, right]))

        self.assertTrue(disjoint.volume_classifiable)
        self.assertEqual(disjoint.classify_clear_point([0, 0, 0]), "solid")
        self.assertEqual(disjoint.classify_clear_point([3, 0, 0]), "solid")
        self.assertEqual(disjoint.classify_clear_point([1.5, 0, 0]), "empty")

        touching = trimesh.creation.box()
        touching.apply_translation([1, 0, 0])
        ambiguous = SolidTopology.from_mesh(
            trimesh.util.concatenate([trimesh.creation.box(), touching])
        )

        self.assertFalse(ambiguous.volume_classifiable)
        self.assertEqual(ambiguous.classify_clear_point([0, 0, 0]), "unknown")
        self.assertEqual(ambiguous.reason, "intersecting_or_unresolved_surfaces")

    def test_inconsistent_face_orientation_is_not_volume_classifiable(self):
        mesh = trimesh.creation.box()
        mesh.faces[0] = mesh.faces[0][::-1]
        topology = SolidTopology.from_mesh(mesh)

        self.assertFalse(topology.volume_classifiable)
        self.assertEqual(topology.classify_clear_point([0, 0, 0]), "unknown")
        self.assertEqual(topology.reason, "inconsistent_winding")

    def test_non_radial_shell_respects_pair_budget(self):
        torus = trimesh.creation.torus(major_radius=2, minor_radius=0.5)
        topology = SolidTopology.from_mesh(torus, pair_budget=0)

        self.assertFalse(topology.volume_classifiable)
        self.assertEqual(topology.reason, "triangle_pair_budget")


if __name__ == "__main__":
    unittest.main()
