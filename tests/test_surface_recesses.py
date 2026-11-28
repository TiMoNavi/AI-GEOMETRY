from unittest import TestCase
from unittest.mock import patch
from fractions import Fraction

import trimesh

from angrid.importers import import_model
from angrid.geometry.assets.native_geometry import generate_plate_asset, set_plate_hole
from angrid.geometry.assets.source_mesh import load_source_part_mesh
from angrid.geometry.assets.voxel_assets import read_octree_node
from angrid.core.errors import WorldError
from angrid.geometry.queries.surface_recesses import analyze_surface_recesses


def pocket_mesh(*, extra_wall_level=False, undercut=False):
    # Closed box with an explicitly wound square mouth and a smaller square floor.
    outer = [(0, 0), (4, 0), (4, 4), (0, 4)]
    opening = [(1, 1), (3, 1), (3, 3), (1, 3)]
    floor = [(1.5, 1.5), (2.5, 1.5), (2.5, 2.5), (1.5, 2.5)]
    rings = [(outer, 0), (outer, 2), (opening, 2)]
    if extra_wall_level:
        rings.append((opening, 1))
    if undercut:
        neck = [(1.25, 1.25), (2.75, 1.25), (2.75, 2.75), (1.25, 2.75)]
        chamber = [(.5, .5), (3.5, .5), (3.5, 3.5), (.5, 3.5)]
        rings.extend([(neck, 1), (chamber, 1)])
    rings.append((floor, 0.5))
    vertices = [(x, y, z) for xy, z in rings for x, y in xy]
    last = len(vertices)-4
    quads = [(3, 2, 1, 0), tuple(range(last, last+4))]
    for i in range(4):
        j = (i+1) % 4
        quads.extend([(i, j, 4+j, 4+i), (4+i, 4+j, 8+j, 8+i)])
        for r in range(8, last, 4):
            quads.append((r+i, r+j, r+4+j, r+4+i))
    faces = [t for a,b,c,d in quads for t in ((a,b,c), (a,c,d))]
    return trimesh.Trimesh(vertices=vertices, faces=faces, process=False)


class SurfaceRecessTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.asset, cls.source = import_model("GLTF/AI_Geometry_Input.glb", voxel_size_m=0.2, part_ids=["B002"])

    def test_three_b002_recesses_have_distinct_evidence_and_metric_coordinates(self):
        result = analyze_surface_recesses(self.asset, self.source, "B002")
        self.assertTrue(result["complete"])
        self.assertEqual(result["geometry_basis"], "hash_verified_source_triangles")
        self.assertEqual(len(result["outer_boundaries"]), 1)
        self.assertEqual(result["through_holes"], [])
        self.assertEqual(len(result["recesses"]), 3)
        floor_faces = set()
        areas = []
        for feature in result["recesses"]:
            self.assertEqual(len(feature["opening_loop_m"]), 4)
            self.assertAlmostEqual(feature["floor_z_m"], .17, places=6)
            self.assertAlmostEqual(feature["depth_m"], .43, places=6)
            self.assertEqual(len(feature["wall_face_ids"]), 8)
            self.assertTrue(set(feature["opening_face_ids"]).issubset(result["top_faces"]))
            self.assertEqual(len(feature["floor_face_ids"]), 2)
            self.assertTrue(floor_faces.isdisjoint(feature["floor_face_ids"]))
            floor_faces.update(feature["floor_face_ids"])
            areas.append(feature["opening_area_m2"])
        for got, target in zip(sorted(areas), [.044144, .059904, .064064]):
            self.assertAlmostEqual(got, target, places=6)

    def test_b002_each_boundary_leaf_contains_a_witness_on_its_cited_face(self):
        part = self.asset["parts"][0]
        mesh = load_source_part_mesh(self.source, self.asset, part)
        result = analyze_surface_recesses(self.asset, self.source, "B002")
        self.assertEqual(len(result["recesses"]), 3)
        for feature in result["recesses"]:
            for role, ids in (("floor", "floor_face_ids"), ("opening_wall", "wall_face_ids")):
                witness = feature["boundary_leaves"][role]
                self.assertEqual(witness["status"], "verified")
                self.assertFalse(witness["candidate_only"])
                self.assertIn(witness["face_id"], feature[ids])
                node = read_octree_node(self.asset, witness["part_id"], witness["depth"], witness["morton"])["node"]
                self.assertEqual((node["depth"], node["morton"], node["state"]),
                                 (witness["depth"], witness["morton"], "boundary"))
                self.assertIn(witness["face_id"], node["surface_refs"])
                weights = witness["barycentric_weights"]
                self.assertTrue(all(w > 0 for w in weights))
                xyz = [sum(Fraction(float(c))*w for c, w in zip(axis, weights)) / sum(weights)
                       for axis in mesh.triangles[witness["face_id"]].T]
                self.assertTrue(all(Fraction(lo) <= p <= Fraction(hi) for lo, p, hi in
                                    zip(witness["bounds_m"]["min"], xyz, witness["bounds_m"]["max"])))
                self.assertEqual(list(map(float, xyz)), witness["point_local_m"])

    def test_through_hole_and_outer_boundary_are_not_labeled_as_pockets(self):
        asset = set_plate_hole(generate_plate_asset(), width_m=.03125)
        result = analyze_surface_recesses(asset, b"", "plate")
        self.assertTrue(result["complete"])
        self.assertEqual(result["recesses"], [])
        hole, = result["through_holes"]
        self.assertEqual(hole["depth_m"], .015625)
        self.assertEqual(hole["entrance_center_m"], [.0625, .0625, .015625])
        self.assertEqual(hole["exit_z_m"], 0)
        self.assertEqual(len(result["outer_boundaries"]), 1)

    def test_sloped_single_wall_and_unresolved_multi_level_wall(self):
        for extra in (False, True):
            mesh = pocket_mesh(extra_wall_level=extra)
            self.assertTrue(mesh.is_volume)
            part = {"part_id": "component", "triangle_count": len(mesh.faces), "closed_mesh": True,
                    "solid_topology": {"volume_classifiable": True, "shell_count": 1,
                                       "shells": [{"orientation": "outward"}]}}
            asset = {"asset_ref": "fixture", "parts": [part]}
            with patch("angrid.geometry.queries.surface_recesses.load_source_part_mesh", return_value=mesh):
                result = analyze_surface_recesses(asset, b"", "component")
            if extra:
                self.assertFalse(result["complete"])
                self.assertEqual(result["unresolved"][0]["reason"], "multi_level_sidewall")
            else:
                recess, = result["recesses"]
                self.assertEqual(recess["opening_area_m2"], 4)
                self.assertEqual(recess["floor"]["area_m2"], 1)
                self.assertEqual(recess["depth_m"], 1.5)

    def test_budget_and_open_surface_report_why_analysis_is_incomplete(self):
        budget = analyze_surface_recesses(self.asset, b"", "B002", triangle_budget=1)
        self.assertEqual(budget["unresolved"], [{"reason": "triangle_budget_reached"}])
        top = analyze_surface_recesses(self.asset, self.source, "B002", top_z_m=1.1)
        self.assertFalse(top["complete"])
        with self.assertRaises(WorldError):
            analyze_surface_recesses(self.asset, self.source, "absent")
        part = {**self.asset["parts"][0], "closed_mesh": False}
        open_result = analyze_surface_recesses({**self.asset, "parts": [part]}, b"", "B002")
        self.assertEqual(open_result["unresolved"][0]["reason"], "requires_single_certified_outward_closed_shell")

    def test_opening_into_internal_chamber_is_not_misreported_as_a_through_hole(self):
        mesh = pocket_mesh(undercut=True)
        self.assertTrue(mesh.is_volume)
        part = {"part_id": "component", "triangle_count": len(mesh.faces), "closed_mesh": True,
                "solid_topology": {"volume_classifiable": True, "shell_count": 1,
                                   "shells": [{"orientation": "outward"}]}}
        with patch("angrid.geometry.queries.surface_recesses.load_source_part_mesh", return_value=mesh):
            result = analyze_surface_recesses({"asset_ref": "fixture", "parts": [part]}, b"", "component")
        self.assertFalse(result["complete"])
        self.assertFalse(result["through_holes"])
        self.assertEqual(result["unresolved"][0]["reason"], "exterior_exit_not_certified")
