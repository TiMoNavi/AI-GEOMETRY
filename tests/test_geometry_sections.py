from contextlib import closing
from pathlib import Path
import math
import unittest
from unittest.mock import patch

import numpy as np
import trimesh

from angrid.geometry.queries.geometry_sections import measure_triangle_mesh_section
from angrid.application.session import Session
from angrid.geometry.queries.plane_candidates import plane_face_candidates
from angrid.core.errors import WorldError
from angrid.core.world import read_json


def octahedron():
    vertices = np.asarray([
        [1, 0, 0], [-1, 0, 0], [0, 1, 0], [0, -1, 0], [0, 0, 1], [0, 0, -1],
    ], dtype=float)
    faces = np.asarray([
        [4, 0, 2], [4, 2, 1], [4, 1, 3], [4, 3, 0],
        [5, 2, 0], [5, 1, 2], [5, 3, 1], [5, 0, 3],
    ], dtype=int)
    return trimesh.Trimesh(vertices=vertices, faces=faces, process=False)


def section(mesh, point, normal, **options):
    return measure_triangle_mesh_section(
        mesh.triangles.tolist(),
        list(range(len(mesh.faces))),
        point,
        normal,
        **options,
    )


class GeometrySectionTests(unittest.TestCase):
    def test_registered_section_prunes_source_faces_and_preserves_the_mesh_contours(self):
        path = Path(__file__).resolve().parents[1] / "examples/m1/empty.json"
        with closing(Session(read_json(path))) as session:
            def call(name, **args):
                reply = session.invoke(name, args, expected_revision=session.revision)
                self.assertEqual(reply["status"], "ok", reply.get("error"))
                return reply["result"]

            asset = call("import_model", source_path="GLTF/AI_Geometry_Input.glb",
                         voxel_size_m=.25, part_ids=["A001"])
            call("instantiate_geometry_asset", base_version=0, asset_ref=asset["asset_ref"],
                 entity_id="sphere", translation_m=[0, 0, 11])
            args = dict(entity_id="sphere", part_id="A001", plane_point_m=[0, 0, 11.5],
                        plane_normal=[0, 0, -4])
            actual = call("geometry-measure-section", **args)
            self.assertEqual(actual["search_method"], "octree")
            self.assertLess(actual["candidate_triangle_count"], actual["source_triangle_count"] // 2)
            self.assertEqual(actual["candidate_triangle_count"], actual["triangles_tested"])
            self.assertTrue(actual["complete_for_section"])
            self.assertFalse(actual["source_complete"])  # Source faces away from this plane were pruned.
            with patch("angrid.geometry.queries.plane_candidates.plane_face_candidates",
                       return_value=(None, {"search_method": "direct", "visited_nodes": 0})):
                direct = call("geometry-measure-section", **args)
            for field in ("segments", "contours", "touch_points_m", "intersected_face_ids", "section_area_m2"):
                self.assertEqual(actual[field], direct[field])

            limited = call("geometry-measure-section", **args, triangle_budget=1)
            self.assertEqual(limited["stop_reason"], "triangle_budget_reached")
            self.assertIsNone(limited["section_area_m2"])
            outside = call("geometry-measure-section", **{**args, "plane_point_m": [0, 0, 20]})
            self.assertEqual(outside["section_area_m2"], 0)
            self.assertEqual(outside["triangles_tested"], 0)

            manifest = session._store.get_asset(asset["asset_ref"])
            part = manifest["parts"][0]
            for evidence in (None, {"candidate_coverage": "legacy"}):
                ids, stats = plane_face_candidates(manifest, {**part, "surface_evidence": evidence},
                                                  [0, 0, 0], [0, 0, 1])
                self.assertIsNone(ids)
                self.assertEqual(stats["search_method"], "direct")

            # Rotate about the translated origin. The same local Z slab now cuts
            # the room's X axis, with a far tangential anchor on the world plane.
            call("geometry-rotate", base_version=1, ids=["sphere"], axis="y", angle_deg=90,
                 pivot_m=[0, 0, 11])
            rotated = call("geometry-measure-section", **{**args, "plane_point_m": [.5, 1e16, 10],
                                                           "plane_normal": [-4, 0, 0]})
            local = call("geometry-measure-section", **{**args, "coordinate_space": "asset_local",
                                                         "plane_point_m": [0, 0, .5]})
            for field in ("intersected_face_ids", "candidate_triangle_count", "visited_nodes"):
                self.assertEqual(rotated[field], actual[field])
                self.assertEqual(local[field], actual[field])
            self.assertAlmostEqual(rotated["section_area_m2"], actual["section_area_m2"])
            self.assertEqual(local["section_area_m2"], actual["section_area_m2"])
            local_points = local["contours"][0]["points_m"]
            expected = sorted((z, y, 11 - x) for x, y, z in local_points)
            np.testing.assert_allclose(sorted(rotated["contours"][0]["points_m"]), expected, atol=1e-12)

    def test_oblique_section_uses_same_plane_with_a_distant_tangential_anchor(self):
        outer = trimesh.creation.box(extents=[2, 2, 2])
        inner = trimesh.creation.box(extents=[1, 1, 1])
        mesh = trimesh.util.concatenate((outer, inner))
        # 2x + 3y = 0 cuts a unit cube in a rectangle of area sqrt(13) / 3.
        expected = (4 - 1) * math.sqrt(13) / 3
        for anchor in ([0, 0, 0], [3e14, -2e14, 0], [3e16, -2e16, 0]):
            with self.subTest(anchor=anchor):
                result = section(mesh, anchor, [2, 3, 0], source_complete=True, closed_mesh=True)
                self.assertEqual(result["area_status"], "determined")
                self.assertAlmostEqual(result["section_area_m2"], expected)
                self.assertEqual(sorted(loop["nesting_depth"] for loop in result["contours"]), [0, 1])

    def test_rotated_world_sections_and_local_sections_use_matching_tree_planes(self):
        path = Path(__file__).resolve().parents[1] / "examples/m1/empty.json"
        with closing(Session(read_json(path))) as session:
            def call(name, **args):
                reply = session.invoke(name, args, expected_revision=session.revision)
                self.assertEqual(reply["status"], "ok", reply.get("error"))
                return reply["result"]

            plate = call("geometry-create-plate", width_m=.25, depth_m=.5, thickness_m=.125,
                         voxel_size_m=.03125)
            call("instantiate_geometry_asset", base_version=0, asset_ref=plate["asset_ref"],
                 entity_id="plate", translation_m=[0, 0, 0])
            call("geometry-rotate", base_version=1, ids=["plate"], pivot_m=[0, 0, 0],
                 axis="x", angle_deg=90)
            for space, z, area in (("world", .375, .25 * .125), ("asset_local", .0625, .25 * .5)):
                args = dict(entity_id="plate", part_id="plate", plane_normal=[0, 0, 1],
                            plane_point_m=[1e16, -1e16, z], coordinate_space=space)
                actual = call("geometry-measure-section", **args)
                self.assertEqual(actual["search_method"], "octree")
                self.assertEqual(actual["section_area_m2"], area)
                with patch("angrid.geometry.queries.plane_candidates.plane_face_candidates",
                           return_value=(None, {"search_method": "direct", "visited_nodes": 0})):
                    direct = call("geometry-measure-section", **args)
                self.assertEqual(actual["segments"], direct["segments"])
                self.assertEqual(actual["section_area_m2"], direct["section_area_m2"])

    def test_world_section_is_independent_of_plane_anchor_far_from_origin(self):
        path = Path(__file__).resolve().parents[1] / "examples/m1/empty.json"
        shift, elevation, side, hole = 1e16, 10, .125, .03125
        with closing(Session(read_json(path))) as session:
            def call(name, **arguments):
                reply = session.invoke(name, arguments, expected_revision=session.revision)
                self.assertEqual(reply["status"], "ok", reply.get("error"))
                return reply["result"]

            plate = call("geometry-create-plate", width_m=side, depth_m=side, thickness_m=side,
                         voxel_size_m=.0625)
            call("instantiate_geometry_asset", base_version=0, asset_ref=plate["asset_ref"],
                 entity_id="cube", translation_m=[0, 0, 0])
            call("geometry-create-assembly", base_version=1, entity_id="frame",
                 translation_m=[shift, shift, elevation])
            call("geometry-reparent-entity", base_version=2, entity_id="cube", parent_id="frame",
                 keep_world=False)
            for width in (0, hole):
                if width:
                    call("geometry-edit-plate-hole", base_version=3, entity_id="cube", width_m=width)
                for space, anchor in (("world", [0, 0, elevation + side / 2]),
                                      ("world", [shift, shift, elevation + side / 2]),
                                      ("asset_local", [0, 0, side / 2])):
                    with self.subTest(width=width, space=space, anchor=anchor):
                        result = call("geometry-measure-section", entity_id="cube", part_id="plate",
                                      coordinate_space=space, plane_point_m=anchor, plane_normal=[0, 0, 1])
                        self.assertEqual(result["area_status"], "determined")
                        self.assertEqual(result["section_area_m2"], side**2 - width**2)
                        loops = sorted(result["contours"], key=lambda loop: loop["nesting_depth"])
                        self.assertEqual([loop["area_m2"] for loop in loops],
                                         [side**2, width**2] if width else [side**2])
                        self.assertTrue(all(loop["closed"] for loop in loops))

    def test_sphere_section_returns_closed_contour_and_area(self):
        mesh = trimesh.creation.icosphere(subdivisions=3, radius=1.0)
        result = section(
            mesh, [0, 0, 0], [0, 0, 4],
            source_complete=True, closed_mesh=True,
        )

        self.assertEqual(result["area_status"], "determined")
        self.assertEqual(result["stop_reason"], "closed_source_contours")
        self.assertEqual(len(result["contours"]), 1)
        self.assertTrue(result["contours"][0]["closed"])
        self.assertAlmostEqual(result["section_area_m2"], np.pi, delta=0.08)
        self.assertAlmostEqual(np.linalg.norm(result["plane_normal"]), 1.0)

    def test_plane_through_mesh_vertices_and_edges_deduplicates_segments(self):
        mesh = octahedron()
        self.assertTrue(mesh.is_watertight)
        result = section(
            mesh, [0, 0, 0], [0, 0, 1],
            source_complete=True, closed_mesh=True,
        )

        self.assertEqual(result["area_status"], "determined")
        self.assertEqual(result["section_area_m2"], 2.0)
        self.assertEqual(len(result["contours"]), 1)
        self.assertEqual(len(result["segments"]), 4)
        self.assertEqual(len(result["intersected_face_ids"]), 8)

    def test_tangent_plane_at_one_vertex_has_zero_area(self):
        mesh = octahedron()
        result = section(
            mesh, [1, 0, 0], [1, 0, 0],
            source_complete=True, closed_mesh=True,
        )

        self.assertEqual(result["area_status"], "determined")
        self.assertEqual(result["section_area_m2"], 0.0)
        self.assertEqual(result["stop_reason"], "empty_or_point_tangent_section")
        self.assertEqual(result["touch_points_m"], [[1.0, 0.0, 0.0]])

    def test_supporting_plane_along_mesh_edge_does_not_claim_positive_area(self):
        mesh = octahedron()
        result = section(
            mesh, [1, 0, 0], [1, 1, 0],
            source_complete=True, closed_mesh=True,
        )

        self.assertEqual(result["area_status"], "unknown")
        self.assertIsNone(result["section_area_m2"])
        self.assertEqual(result["stop_reason"], "open_or_branched_section")
        self.assertEqual(len(result["segments"]), 1)

    def test_self_intersecting_contour_returns_unknown_area(self):
        points = [[0, 0, 0], [1, 1, 0], [0, 1, 0], [1, 0, 0]]
        apexes = [[0.5, 0.2, 1], [0.8, 0.8, 1], [0.5, 0.8, 1], [0.2, 0.2, 1]]
        triangles = [
            [points[index], points[(index + 1) % 4], apexes[index]]
            for index in range(4)
        ]
        result = measure_triangle_mesh_section(
            triangles, [0, 1, 2, 3], [0, 0, 0], [0, 0, 1],
            source_complete=True, closed_mesh=True,
        )

        self.assertEqual(result["area_status"], "unknown")
        self.assertIsNone(result["section_area_m2"])
        self.assertEqual(result["stop_reason"], "intersecting_or_touching_contours")

    def test_nested_closed_shells_subtract_inner_section(self):
        outer = trimesh.creation.box(extents=[4.0, 4.0, 4.0])
        inner = trimesh.creation.box(extents=[2.0, 2.0, 2.0])
        mesh = trimesh.util.concatenate((outer, inner))
        result = section(
            mesh, [0, 0, 0], [0, 0, 1],
            source_complete=True, closed_mesh=True,
        )

        self.assertEqual(result["area_status"], "determined")
        self.assertEqual(len(result["contours"]), 2)
        self.assertEqual(sorted(contour["nesting_depth"] for contour in result["contours"]), [0, 1])
        self.assertEqual(result["section_area_m2"], 12.0)

    def test_open_mesh_returns_observed_segments_but_unknown_area(self):
        triangle = [[[0, 0, -1], [1, 0, 1], [0, 1, 1]]]
        result = measure_triangle_mesh_section(
            triangle, [10], [0, 0, 0], [0, 0, 1],
            source_complete=True, closed_mesh=False,
        )

        self.assertEqual(result["area_status"], "unknown")
        self.assertIsNone(result["section_area_m2"])
        self.assertEqual(result["stop_reason"], "open_mesh_section")
        self.assertEqual(len(result["segments"]), 1)
        self.assertEqual(result["segments"][0]["face_ids"], [10])

    def test_coplanar_triangle_returns_unknown_instead_of_guessing(self):
        triangle = [[[0, 0, 0], [1, 0, 0], [0, 1, 0]]]
        result = measure_triangle_mesh_section(
            triangle, [3], [0, 0, 0], [0, 0, 1],
            source_complete=True, closed_mesh=True,
        )

        self.assertEqual(result["area_status"], "unknown")
        self.assertIsNone(result["section_area_m2"])
        self.assertEqual(result["stop_reason"], "plane_coplanar_with_surface")
        self.assertEqual(result["coplanar_face_ids"], [3])

    def test_incomplete_coverage_and_budget_exhaustion_do_not_claim_area(self):
        mesh = octahedron()
        incomplete = section(
            mesh, [0, 0, 0], [0, 0, 1],
            source_complete=False, closed_mesh=True,
        )
        budgeted = section(
            mesh, [0, 0, 0], [0, 0, 1],
            source_complete=True, closed_mesh=True, triangle_budget=4,
        )

        self.assertEqual(incomplete["stop_reason"], "incomplete_source_surface_coverage")
        self.assertIsNone(incomplete["section_area_m2"])
        self.assertEqual(budgeted["stop_reason"], "triangle_budget_reached")
        self.assertIsNone(budgeted["section_area_m2"])
        self.assertFalse(budgeted["complete_for_section"])

    def test_invalid_normal_and_repeated_face_ids_are_rejected(self):
        with self.assertRaises(WorldError):
            measure_triangle_mesh_section(
                [[[0, 0, 0], [1, 0, 0], [0, 1, 0]]],
                [0], [0, 0, 0], [0, 0, 0],
            )
        with self.assertRaises(WorldError):
            measure_triangle_mesh_section(
                [
                    [[0, 0, 0], [1, 0, 0], [0, 1, 0]],
                    [[0, 0, 1], [1, 0, 1], [0, 1, 1]],
                ],
                [4, 4], [0, 0, 0], [0, 0, 1],
            )


if __name__ == "__main__":
    unittest.main()
