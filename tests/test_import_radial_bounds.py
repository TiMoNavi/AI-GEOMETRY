import unittest
from contextlib import closing
from fractions import Fraction
from unittest.mock import patch

import numpy as np
import trimesh

from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.rotation import axis_angle_rotation
from angrid.core.world import read_json
from angrid.geometry.io.glb_voxelization import voxelize_glb
from angrid.geometry.io.radial_bounds import build_radial_bounds
from angrid.geometry.queries.plane_candidates import plane_face_candidates
from angrid.geometry.topology.solid_topology import SolidTopology


class ImportRadialBoundsTests(unittest.TestCase):
    def test_rotated_world_sections_keep_original_faces_with_fewer_tree_reads(self):
        scene = trimesh.Scene()
        scene.add_geometry(trimesh.creation.icosphere(subdivisions=2), node_name="sample-17")
        blob = scene.export(file_type="glb")
        faces = {}
        asset = voxelize_glb(blob, .1, surface_faces=faces)
        center = np.array(asset["parts"][0]["radial_bounds"]["center_m"])
        rotation = {"axis": [1, 2, 3], "angle_deg": 37}
        matrix = np.asarray(axis_angle_rotation(rotation["axis"], rotation["angle_deg"]))
        shift = [2., -7., 4.]

        def without_radial(asset, part, *args, **kwargs):
            legacy_part = dict(part)
            del legacy_part["radial_bounds"]
            return plane_face_candidates(asset, legacy_part, *args, **kwargs)

        with closing(Session(read_json(EMPTY_WORLD))) as session:
            def call(name, **args):
                reply = session.invoke(name, args, expected_revision=session.revision)
                self.assertEqual(reply["status"], "ok", reply.get("error"))
                return reply["result"]

            ref = asset["asset_ref"]
            session._store.put_geometry_blob(asset["source_blob_ref"], blob)
            session._store.put_asset(ref, asset, surface_faces=faces)
            call("model-instantiate-geometry-assets", base_version=0, instances=[
                {"entity_id": "placed", "asset_ref": ref, "translation_m": shift, "rotation": rotation}])
            for name, normal, offset in (("center", [0, 0, 1], 0), ("oblique", [1, 2, 4], .31),
                                         ("tangent", [1, 0, 0], 1), ("outside", [1, 0, 0], 1.2)):
                with self.subTest(plane=name):
                    unit = normal / np.linalg.norm(normal)
                    args = dict(entity_id="placed", part_id="sample-17", surface_policy="indexed_only",
                                plane_normal=(matrix @ unit).tolist(),
                                plane_point_m=(matrix @ (center + offset * unit) + shift).tolist())
                    actual = call("geometry-measure-section", **args)
                    with patch("angrid.geometry.queries.plane_candidates.plane_face_candidates", without_radial):
                        baseline = call("geometry-measure-section", **args)
                    for key in ("segments", "contours", "touch_points_m", "intersected_face_ids", "section_area_m2"):
                        self.assertEqual(actual[key], baseline[key], key)
                    if name == "center":
                        self.assertLess(actual["geometry_reads"]["indexed_node_lookups"],
                                        baseline["geometry_reads"]["indexed_node_lookups"])
                    if name in ("center", "oblique"):
                        self.assertGreater(actual["section_area_m2"], 0)
                    elif name == "tangent":
                        self.assertTrue(actual["touch_points_m"])
                    else:
                        self.assertEqual(actual["section_area_m2"], 0)

    def test_bounds_enclose_triangle_interiors_for_an_irregular_translated_shell_in_both_windings(self):
        mesh = trimesh.creation.icosphere(subdivisions=1)
        mesh.apply_scale([1., 1.025, 1.01])
        mesh.apply_translation([2 ** 24, -2 ** 25, .375])
        for winding in ("outward", "inward"):
            with self.subTest(winding=winding):
                topology = SolidTopology.from_mesh(mesh)
                self.assertEqual(topology.shells[0].orientation, winding)
                result = build_radial_bounds(mesh, topology.summary(), .02)
                self.assertIsNotNone(result)
                center = np.array(list(map(Fraction, result["center_m"])), dtype=object)
                inner2 = Fraction(result["inner_radius_m"]) ** 2
                outer2 = Fraction(result["outer_radius_m"]) ** 2
                self.assertEqual(topology.classify_clear_point(result["center_m"]), "solid")
                points = np.asarray([list(map(Fraction, v)) for v in mesh.vertices], dtype=object) - center
                self.assertGreater(inner2, 0)
                self.assertLess(inner2, min(np.dot(v, v) for v in points))
                self.assertLessEqual(max(np.dot(v, v) for v in points), outer2)
                for a, b, c in points[mesh.faces]:
                    normal = np.cross(b - a, c - a)
                    self.assertLessEqual(inner2 * np.dot(normal, normal), np.dot(normal, a) ** 2)
                mesh.invert()

    def test_open_hollow_flat_and_cubic_shapes_skip_integer_geometry(self):
        sphere = trimesh.creation.icosphere(subdivisions=1)
        sheet = sphere.copy()
        sheet.update_faces(np.arange(len(sheet.faces)) != 0)
        hollow = trimesh.util.concatenate([sphere, sphere.copy().apply_scale(.5)])
        with patch("angrid.geometry.io.radial_bounds._integer_offsets", side_effect=AssertionError("integer pass")):
            for shape in (sheet, hollow, trimesh.creation.box(), trimesh.creation.box(extents=[2, 1, .01])):
                topology = SolidTopology.from_mesh(shape)
                self.assertIsNone(build_radial_bounds(shape, topology.summary(), .1))
