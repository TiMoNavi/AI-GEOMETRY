from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

import numpy as np
import trimesh

from angrid.geometry.assets.adaptive import IndexedAsset
from angrid.geometry.queries.geometry_point import DEFAULT_TRIANGLE_BUDGET, query_point_to_part
from angrid.importers import import_model
from angrid.geometry.assets.voxel_assets import MAX_TRIANGLES, _asset_digest
from angrid.geometry.assets.source_mesh import load_source_part_mesh
from angrid.geometry.assets.native_geometry import generate_plate_asset
from angrid.core.rotation import axis_angle_rotation
from angrid.core.errors import WorldError


ROOT = Path(__file__).resolve().parents[1]
MODEL_ROOT = ROOT / "competition" / "AI-Geometry-Models" / "GLTF"


def import_mesh(mesh, voxel_size_m=.25):
    source_bytes = trimesh.Scene(mesh).export(file_type="glb")
    with TemporaryDirectory(dir=MODEL_ROOT) as directory:
        source_path = Path(directory) / "point-query-test.glb"
        source_path.write_bytes(source_bytes)
        asset, source_bytes = import_model(str(source_path), voxel_size_m=voxel_size_m)
    return asset, source_bytes, asset["parts"][0]["part_id"]


class GeometryPointTests(unittest.TestCase):
    def test_rotated_point_to_source_threshold_in_world_metres(self):
        native = generate_plate_asset(width_m=1, depth_m=1, thickness_m=1, voxel_size_m=.25)
        imported = import_mesh(trimesh.creation.box(extents=[1, 1, 1]))
        rotation = axis_angle_rotation("z", 10)
        for asset, blob, part in ((native, b"", "plate"), imported):
            args = dict(translation_m=[2, 3, 4], rotation_axes=rotation)
            # The point is one metre below the model's vertical edge in world Y.
            # This remains true with the stored finite coefficients of its rotation.
            point = [2, 2, 4.5]
            query = query_point_to_part(asset, blob, part, point, **args)
            self.assertEqual(query["distance_interval_m"], [1, 1])
            self.assertEqual(query["nearest_point_world_m"], [2, 3, 4.5])
            self.assertEqual(query["nearest_point_local_m"], [0, 0, .5])
            equal = query_point_to_part(asset, blob, part, point, threshold_m=1, **args)
            self.assertTrue(equal["meets_threshold"])

    def test_closed_cube_reports_inside_outside_surface_and_translated_witness(self):
        asset, source_bytes, part_id = import_mesh(trimesh.creation.box(extents=[2, 2, 2]))
        part = asset["parts"][0]
        self.assertTrue(part["closed_mesh"])
        translation = [4, -2, 1]

        inside = query_point_to_part(
            asset, source_bytes, part_id, [4.5, -1.5, 1.5], translation_m=translation,
        )
        self.assertEqual(inside["point_classification"], "inside")
        self.assertAlmostEqual(inside["unsigned_distance_m"], .5)
        self.assertAlmostEqual(inside["signed_distance_m"], -.5)
        self.assertLess(inside["triangles_tested"], part["triangle_count"])
        self.assertEqual(inside["volume_classification_triangles"], part["triangle_count"])
        self.assertEqual(inside["triangle_budget"], DEFAULT_TRIANGLE_BUDGET)
        self.assertEqual(inside["candidate_coverage_status"], "conservative_complete")
        self.assertEqual(inside["nearest_point_world_m"], [4.0, -1.5, 1.5])
        self.assertIsInstance(inside["nearest_face_id"], int)

        outside = query_point_to_part(
            asset, source_bytes, part_id, [7, -1, 2], translation_m=translation,
        )
        self.assertEqual(outside["point_classification"], "outside")
        self.assertGreater(outside["signed_distance_m"], 0)
        self.assertAlmostEqual(outside["unsigned_distance_m"], 1)

        surface = query_point_to_part(
            asset, source_bytes, part_id, [4, -1.5, 1.5], translation_m=translation,
        )
        self.assertEqual(surface["point_classification"], "surface")
        self.assertEqual(surface["signed_distance_m"], 0)
        self.assertEqual(surface["unsigned_distance_m"], 0)

    def test_open_triangle_reports_unsigned_surface_distance_and_unknown_volume(self):
        mesh = trimesh.Trimesh(
            vertices=[[0, 0, 0], [1, 0, 0], [0, 1, 0]],
            faces=[[0, 1, 2]], process=False,
        )
        asset, source_bytes, part_id = import_mesh(mesh)
        self.assertFalse(asset["parts"][0]["closed_mesh"])

        result = query_point_to_part(asset, source_bytes, part_id, [1 / 3, .25, 1 / 3])

        self.assertEqual(result["point_classification"], "unknown")
        self.assertIsNone(result["signed_distance_m"])
        self.assertAlmostEqual(result["unsigned_distance_m"], .25)
        self.assertEqual(result["stop_reason"], "open_mesh_surface_only")

    def test_closed_but_invalid_shells_keep_volume_query_undetermined(self):
        left = trimesh.creation.box(extents=[1, 1, 1])
        right = trimesh.creation.box(extents=[1, 1, 1])
        right.apply_translation([0.5, 0, 0])
        mesh = trimesh.util.concatenate([left, right])
        with TemporaryDirectory(dir=MODEL_ROOT) as directory:
            source_path = Path(directory) / "overlapping-shells.glb"
            source_path.write_bytes(trimesh.Scene(mesh).export(file_type="glb"))
            asset, source_bytes = import_model(str(source_path), voxel_size_m=0.25)
        part = asset["parts"][0]

        result = query_point_to_part(asset, source_bytes, part["part_id"], [0.25, 0.1, 0.1])

        self.assertTrue(result["closed_mesh"])
        self.assertEqual(result["point_classification"], "undetermined")
        self.assertEqual(result["stop_reason"], "intersecting_or_unresolved_surfaces")
        self.assertIsNone(result["signed_distance_m"])

    def test_same_orientation_nested_shell_distance_and_sign(self):
        mesh = trimesh.util.concatenate([
            trimesh.creation.box(extents=[4, 4, 4]), trimesh.creation.box(extents=[2, 2, 2])
        ])
        asset, source, name = import_mesh(mesh, voxel_size_m=.5)
        cavity = query_point_to_part(asset, source, name, [2, 2, 2])
        wall = query_point_to_part(asset, source, name, [.5, 2, 2])
        self.assertEqual(cavity["signed_distance_m"], 1)
        self.assertEqual(wall["signed_distance_m"], -.5)

    def test_surface_query_refuses_incomplete_candidate_coverage(self):
        mesh = trimesh.creation.box(extents=[2, 2, 2])
        asset, source_bytes, part_id = import_mesh(mesh)
        partial = deepcopy(asset)
        part = next(item for item in partial["parts"] if item["part_id"] == part_id)
        part["surface_evidence"] = {
            "representation": "source_triangle_candidates",
            "method": "voxel_subdivision_vertex_hits_v1",
            "face_index_space": "normalized_part_triangle_order",
            "coordinate_space": "asset_local",
        }
        for node in part["octree"]["nodes"]:
            if node.get("surface_refs"):
                node["surface_refs"] = [face_id for face_id in node["surface_refs"] if face_id != 0] or [1]
        partial["asset_ref"] = _asset_digest(partial)

        result = query_point_to_part(partial, source_bytes, part_id, [.5, .5, .5])

        self.assertEqual(result["candidate_coverage_status"], "unverified_candidate_subset")
        self.assertFalse(result["complete_for_source_surface"])
        self.assertEqual(result["point_classification"], "undetermined")
        self.assertIsNone(result["unsigned_distance_m"])
        self.assertEqual(result["triangles_tested"], 0)

    def test_triangle_budget_is_checked_and_bounded_by_importer_limit(self):
        asset, source_bytes, part_id = import_mesh(trimesh.creation.box(extents=[2, 2, 2]))
        result = query_point_to_part(asset, source_bytes, part_id, [.5, .5, .5], triangle_budget=1)
        lo, hi = result["distance_interval_m"]
        self.assertLessEqual(lo, .5)
        self.assertGreaterEqual(hi, .5)
        self.assertIsNone(result["unsigned_distance_m"])
        self.assertEqual(result["stop_reason"], "triangle_budget_reached")
        self.assertEqual(result["triangles_tested"], 1)
        self.assertGreater(result["unresolved_count"], 0)
        self.assertEqual(set(result["next_region"]), {"depth", "morton"})
        with self.assertRaisesRegex(WorldError, "triangle_budget must be an integer"):
            query_point_to_part(asset, source_bytes, part_id, [.5, .5, .5], triangle_budget=MAX_TRIANGLES + 1)
        with self.assertRaisesRegex(WorldError, "point_m"):
            query_point_to_part(asset, source_bytes, part_id, [0, 0, float("nan")])
        with self.assertRaisesRegex(WorldError, "translation_m"):
            query_point_to_part(asset, source_bytes, part_id, [0, 0, 0], translation_m=[0, 0])

    def test_threshold_and_node_budget_can_finish_without_decoding_source(self):
        asset, _, name = import_mesh(trimesh.creation.box(extents=[2, 2, 2]))
        part = asset["parts"][0]
        tree = dict(part["octree"])
        nodes = {(n["depth"], n["morton"]): n for n in tree.pop("nodes")}
        read = Mock(side_effect=lambda p, depth, morton: nodes[depth, morton])
        part = dict(part, octree=tree, indexed_surface_face_count=part["triangle_count"])
        indexed = IndexedAsset(dict(asset, parts=[part]), read)
        source = Mock(side_effect=AssertionError("unexpected GLB read"))
        far = query_point_to_part(indexed, source, name, [15, 0, 0], max_cells=1, threshold_m=2)
        self.assertTrue(far["meets_threshold"])
        self.assertIsNone(far["distance_interval_m"][1])
        read.assert_not_called()
        near = query_point_to_part(indexed, source, name, [.5, .5, .5], max_cells=1, threshold_m=.5)
        self.assertIsNone(near["meets_threshold"])
        self.assertEqual(near["stop_reason"], "node_budget_reached")
        self.assertEqual(read.call_count, 1)
        self.assertEqual(near["visited_nodes"], read.call_count)
        source.assert_not_called()

    def test_slope_distance_agrees_with_full_source_search_and_inclusive_threshold(self):
        asset, source, name = import_mesh(trimesh.creation.icosphere(subdivisions=1), voxel_size_m=.3)
        part = asset["parts"][0]
        mesh = load_source_part_mesh(source, asset, part)
        points = [[2.25, .12, .89], [.41, 1.17, .73], [.07, .27, 1.38]]
        _, reference, _ = trimesh.proximity.closest_point_naive(mesh, np.asarray(points))
        for point, expected in zip(points, reference):
            result = query_point_to_part(asset, source, name, point)
            self.assertAlmostEqual(result["unsigned_distance_m"], expected)
            self.assertLess(result["triangles_tested"], len(mesh.faces))
            self.assertTrue(result["distance_exact"])
        cube, raw, name = import_mesh(trimesh.creation.box(extents=[2, 2, 2]))
        equal = query_point_to_part(cube, raw, name, [.5, .5, .5], threshold_m=.5)
        above = query_point_to_part(cube, raw, name, [.5, .5, .5], threshold_m=.51)
        self.assertTrue(equal["meets_threshold"])
        self.assertFalse(above["meets_threshold"])
        self.assertEqual(above["volume_classification_triangles"], 0)
        self.assertLess(above["visited_nodes"], equal["visited_nodes"])

    def test_resume_carries_node_and_face_work_through_volume_classification(self):
        asset, raw, name = import_mesh(trimesh.creation.box(extents=[2, 2, 2]))
        point = [.5, .5, .5]
        part = asset["parts"][0]
        tree = dict(part["octree"])
        nodes = {(node["depth"], node["morton"]): node for node in tree.pop("nodes")}
        read = Mock(side_effect=lambda part, depth, morton: nodes[depth, morton])
        indexed_part = dict(part, octree=tree, indexed_surface_face_count=part["triangle_count"])
        indexed = IndexedAsset(dict(asset, parts=[indexed_part]), read)
        reference = query_point_to_part(asset, raw, name, point)
        load = Mock(return_value=raw)
        callbacks = []
        initial = query_point_to_part(indexed, load, name, point, max_cells=1, triangle_budget=1,
                                      _suspend=callbacks.append)
        self.assertEqual(initial["stop_reason"], "node_budget_reached")
        first_surface = callbacks.pop()(10000)
        self.assertEqual(first_surface["stop_reason"], "triangle_budget_reached")
        signed_pending = callbacks.pop()(1, triangle_budget=reference["triangles_tested"] - 1)
        self.assertEqual(signed_pending["stop_reason"], "volume_triangle_budget_reached")
        result = callbacks.pop()(1, triangle_budget=part["triangle_count"])
        self.assertFalse(callbacks)
        for key in ("visited_nodes", "triangles_tested", "volume_classification_triangles",
                    "nearest_face_id", "signed_distance_m", "point_classification"):
            self.assertEqual(result[key], reference[key], key)
        self.assertEqual(result["visited_nodes"], read.call_count)
        load.assert_called_once_with()
        self.assertEqual(initial["triangles_tested"], 0)
        self.assertIsNone(signed_pending["signed_distance_m"])

if __name__ == "__main__":
    unittest.main()
