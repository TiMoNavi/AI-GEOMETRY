import unittest
from unittest.mock import patch

import numpy as np
import trimesh

from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.rotation import axis_angle_rotation, rotate_vector
from angrid.core.world import read_json
from angrid.geometry.io.prismatic_profile import build_prismatic_profile
from angrid.geometry.topology.solid_topology import SolidTopology


class PrismaticProfileTests(unittest.TestCase):
    def test_rotated_extrusion_and_tapered_counterexample(self):
        part = trimesh.creation.box(extents=[3., 2., .3])
        part.apply_transform(trimesh.transformations.rotation_matrix(.68, [1, -3, 2], [4, 7, -2]))
        profile = build_prismatic_profile(part, SolidTopology.from_mesh(part).summary())
        self.assertAlmostEqual(profile["thickness_m"], .3)
        self.assertEqual(list(map(len, profile["base_rings_m"])), [4])
        tapered = trimesh.creation.box()
        tapered.vertices[tapered.vertices[:, 2] > 0, :2] *= .7
        self.assertIsNone(build_prismatic_profile(tapered, SolidTopology.from_mesh(tapered).summary()))
        tapered.update_faces(np.arange(len(tapered.faces) - 1))
        self.assertIsNone(build_prismatic_profile(tapered, SolidTopology.from_mesh(tapered).summary()))

    def test_hole_and_concavity_survive_import_then_sections_skip_the_tree(self):
        session = Session(read_json(EMPTY_WORLD))
        self.addCleanup(session.close)

        def call(name, **args):
            result = session.invoke(name, args, expected_revision=session.revision)
            self.assertEqual(result["status"], "ok", result)
            return result["result"]

        asset = call("import_model", source_path="GLTF/AI_Geometry_Input.glb",
                     part_ids=["C002", "C003"], voxel_size_m=.20)
        summary = call("list_geometry_parts", asset_ref=asset["asset_ref"])["parts"]
        self.assertEqual([p["prismatic_profile_summary"]["ring_count"] for p in summary], [1, 2])
        call("instantiate_geometry_asset", base_version=0, entity_id="stationary", asset_ref=asset["asset_ref"],
             translation_m=[.8, 2.1, 1.5])
        for part in asset["parts"]:
            normal = part["prismatic_profile_summary"]["axis"]
            bounds = part["bounds_m"]
            point = np.mean([bounds["min"], bounds["max"]], axis=0).tolist()
            spec = dict(entity_id="stationary", part_id=part["part_id"], plane_normal=normal,
                        plane_point_m=point, coordinate_space="asset_local", surface_policy="indexed_only")
            indexed = call("geometry-measure-section", **spec)
            self.assertEqual(indexed["geometry_reads"]["indexed_node_lookups"], 0)
            self.assertEqual(indexed["search_method"], "prismatic_profile")
            self.assertAlmostEqual(indexed["section_area_m2"], 9.9 if part["part_id"] == "C002" else 13.64, places=5)
            with patch("angrid.geometry.io.prismatic_profile.profile_section_candidates", return_value=None):
                octree = call("geometry-measure-section", **spec)
            self.assertGreater(octree["geometry_reads"]["indexed_node_lookups"], 0)
            for key in ("section_area_m2", "contours", "segments", "intersected_face_ids", "stop_reason"):
                self.assertEqual(indexed[key], octree[key])
            limited = call("geometry-measure-section", **spec, triangle_budget=1)
            self.assertIsNone(limited["section_area_m2"])
            cap = np.array(point) - np.array(normal) * part["prismatic_profile_summary"]["thickness_m"] / 2
            on_cap = call("geometry-measure-section", **{**spec, "plane_point_m": cap.tolist()},
                          tolerance_m=1e-6)
            self.assertEqual(on_cap["search_method"], "octree")

        shift = [.8, 2.1, 1.5]
        rotation_axis = [1., 2., -3.]
        axes = axis_angle_rotation(rotation_axis, 53)
        call("geometry-rotate", base_version=1, ids=["stationary"], axis=rotation_axis,
             angle_deg=53, pivot_m=shift)
        rotated = call("geometry-measure-section", **{
            **spec, "coordinate_space": "world", "plane_normal": list(rotate_vector(axes, normal)),
            "plane_point_m": (np.asarray(shift) + rotate_vector(axes, point)).tolist()})
        self.assertEqual(rotated["search_method"], "prismatic_profile")
        self.assertAlmostEqual(rotated["section_area_m2"], 13.64, places=5)
