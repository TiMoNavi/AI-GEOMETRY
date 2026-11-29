from copy import deepcopy
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import trimesh

from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.world import read_json
from angrid.geometry.queries.geometry_components import DEFAULT_TRIANGLE_BUDGET, analyze_connected_components
from angrid.importers import import_model
from angrid.geometry.assets.voxel_assets import MAX_TRIANGLES, _asset_digest
from angrid.core.errors import WorldError


ROOT = Path(__file__).resolve().parents[1]
MODEL_ROOT = ROOT / "competition" / "AI-Geometry-Models" / "GLTF"


def imported_mesh(vertices, faces):
    mesh = trimesh.Trimesh(vertices=vertices, faces=faces, process=False)
    source_bytes = trimesh.Scene(mesh).export(file_type="glb")
    with TemporaryDirectory(dir=MODEL_ROOT) as directory:
        source_path = Path(directory) / "component-test.glb"
        source_path.write_bytes(source_bytes)
        asset, source_bytes = import_model(str(source_path), voxel_size_m=.25)
    return asset, source_bytes, asset["parts"][0]["part_id"]


class GeometryComponentTests(unittest.TestCase):
    def test_session_reuses_groups_across_different_pages_and_triangles_without_reloading(self):
        asset, source, part = imported_mesh(
            [[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0], [3, 0, 0], [4, 0, 0], [3, 1, 0]],
            [[0, 1, 2], [4, 5, 6], [1, 3, 2]])
        with closing(Session(read_json(EMPTY_WORLD))) as session:
            with session.locked_store() as store:
                store.put_asset(asset["asset_ref"], asset)
                store.put_geometry_blob(asset["source_blob_ref"], source)

            def call(**kwargs):
                return session.invoke("analyze_geometry_components", {
                    "asset_ref": asset["asset_ref"], "part_id": part, **kwargs})

            first = call(component_limit=1)
            self.assertEqual(first["status"], "ok", first.get("error"))
            self.assertFalse(first["result"]["geometry_reads"]["component_index_cache_hit"])
            self.assertEqual(first["result"]["geometry_reads"]["source_mesh_faces_loaded"], 3)
            self.assertNotIn("next_face_call", first["result"])
            name = first["result"]["components"][0]["component_id"]
            with patch.object(store, "get_asset", side_effect=AssertionError("manifest re-read")):
                for face_offset, ids in [(0, [0]), (1, [2]), (2, [])]:
                    page = call(component_offset=1, component_id=name, face_offset=face_offset, face_limit=1,
                                triangle_budget=3, include_triangles=True)["result"]
                    reference = analyze_connected_components(
                        asset, source, part, component_offset=1, component_id=name, face_offset=face_offset,
                        face_limit=1, triangle_budget=3, include_triangles=True)
                    self.assertEqual(page["selected_component"]["face_ids"], ids)
                    self.assertEqual({k: page[k] for k in reference}, reference)
                    self.assertTrue(page["geometry_reads"]["component_index_cache_hit"])
                    self.assertEqual(page["source_triangle_reads"], 0)
                self.assertIn("exceeds triangle_budget", call(triangle_budget=2)["error"])
                self.assertIn("unknown component_id", call(component_id="missing")["error"])

                first_args = {"asset_ref": asset["asset_ref"], "part_id": part, "component_id": name + "0",
                              "component_offset": 1, "component_limit": 1, "face_limit": 1,
                              "triangle_budget": 3, "include_triangles": True}
                first_page = call(**first_args)["result"]
                continuation = first_page["next_face_call"]
                self.assertEqual(continuation, {
                    "name": "analyze_geometry_components", "include_diagnostics": True,
                    "arguments": {**first_args, "component_id": name, "face_offset": 1}})
                second_page = session.invoke(continuation["name"], continuation["arguments"])["result"]
                self.assertEqual(second_page["selected_component"]["face_ids"], [2])
                self.assertEqual(len(second_page["selected_component"]["triangles_m"]), 1)
                self.assertIsNone(second_page["next_face_call"])
                self.assertEqual(call(**first_args)["result"]["selected_component"], first_page["selected_component"])

    def test_triangles_sharing_indexed_vertices_form_one_component(self):
        asset, source_bytes, part_id = imported_mesh(
            [[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0]],
            [[0, 1, 2], [1, 3, 2]],
        )

        result = analyze_connected_components(asset, source_bytes, part_id)

        self.assertTrue(result["complete_for_source_surface"])
        self.assertEqual(result["candidate_coverage_status"], "conservative_complete")
        self.assertEqual(result["triangle_budget"], DEFAULT_TRIANGLE_BUDGET)
        self.assertEqual(result["source_component_count"], 1)
        self.assertEqual(result["candidate_face_count"], 2)
        component = result["components"][0]
        self.assertEqual(component["component_id"], f"{part_id}:component:0")
        self.assertEqual(component["face_count"], 2)
        extents = [high - low for low, high in zip(
            component["bounds_m"]["min"], component["bounds_m"]["max"])]
        self.assertEqual(sorted(extents), [0.0, 1.0, 1.0])
        self.assertAlmostEqual(component["area_m2"], 1.0)
        self.assertEqual(result["component_semantics"], "topological_surface_connectivity_only")
        first_face = analyze_connected_components(
            asset, source_bytes, part_id, component_id=component["component_id"], face_limit=1,
        )
        self.assertEqual(first_face["selected_component"]["face_ids"], [0])
        self.assertEqual(first_face["selected_component"]["next_face_offset"], 1)
        second_face = analyze_connected_components(
            asset, source_bytes, part_id, component_id=component["component_id"],
            face_offset=1, face_limit=1,
        )
        self.assertEqual(second_face["selected_component"]["face_ids"], [1])
        self.assertIsNone(second_face["selected_component"]["next_face_offset"])

    def test_disconnected_triangles_have_stable_ids_and_paged_face_indices(self):
        asset, source_bytes, part_id = imported_mesh(
            [[0, 0, 0], [1, 0, 0], [0, 1, 0],
             [3, 0, 0], [4, 0, 0], [3, 1, 0]],
            [[0, 1, 2], [3, 4, 5]],
        )

        first_page = analyze_connected_components(
            asset, source_bytes, part_id, component_limit=1,
        )

        self.assertEqual(first_page["source_component_count"], 2)
        self.assertEqual(len(first_page["components"]), 1)
        self.assertEqual(first_page["next_component_offset"], 1)
        first_component_id = first_page["components"][0]["component_id"]
        first_detail = analyze_connected_components(
            asset, source_bytes, part_id, component_id=first_component_id, face_limit=1, include_triangles=True,
        )
        self.assertEqual(first_detail["selected_component"]["face_ids"], [0])
        self.assertEqual(first_detail["selected_component"]["coordinate_space"], "asset_local")
        self.assertEqual(sorted(first_detail["selected_component"]["triangles_m"][0]),
                         [[0., 0., 0.], [0., 0., 1.], [1., 0., 0.]])
        self.assertIsNone(first_detail["selected_component"]["next_face_offset"])
        self.assertEqual(first_detail["selected_component"]["face_count"], 1)

        next_page = analyze_connected_components(
            asset, source_bytes, part_id, component_offset=1, component_limit=1,
        )
        self.assertEqual(next_page["components"][0]["component_id"], f"{part_id}:component:1")
        self.assertNotEqual(first_component_id, next_page["components"][0]["component_id"])

    def test_old_asset_without_surface_candidates_reports_unavailable_coverage(self):
        asset, source_bytes, part_id = imported_mesh(
            [[0, 0, 0], [1, 0, 0], [0, 1, 0]], [[0, 1, 2]],
        )
        legacy = deepcopy(asset)
        part = next(item for item in legacy["parts"] if item["part_id"] == part_id)
        part.pop("surface_evidence")
        for node in part["octree"]["nodes"]:
            node.pop("surface_refs", None)
        legacy["asset_ref"] = _asset_digest(legacy)

        result = analyze_connected_components(legacy, source_bytes, part_id)

        self.assertEqual(result["candidate_coverage_status"], "unavailable_legacy")
        self.assertFalse(result["complete_for_source_surface"])
        self.assertIsNone(result["source_component_count"])
        self.assertEqual(result["observed_component_count"], 0)
        self.assertEqual(result["components"], [])

    def test_legacy_candidate_subset_is_reported_as_unverified(self):
        asset, source_bytes, part_id = imported_mesh(
            [[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0]],
            [[0, 1, 2], [1, 3, 2]],
        )
        legacy = deepcopy(asset)
        part = next(item for item in legacy["parts"] if item["part_id"] == part_id)
        part["surface_evidence"] = {
            "representation": "source_triangle_candidates",
            "method": "voxel_subdivision_vertex_hits_v1",
            "face_index_space": "normalized_part_triangle_order",
            "coordinate_space": "asset_local",
        }
        for node in part["octree"]["nodes"]:
            if node.get("surface_refs"):
                remaining = [face_id for face_id in node["surface_refs"] if face_id != 1]
                node["surface_refs"] = remaining or [0]
        legacy["asset_ref"] = _asset_digest(legacy)

        result = analyze_connected_components(legacy, source_bytes, part_id)

        self.assertEqual(result["candidate_coverage_status"], "unverified_candidate_subset")
        self.assertFalse(result["complete_for_source_surface"])
        self.assertEqual(result["candidate_face_count"], 1)
        self.assertIsNone(result["source_component_count"])
        detail = analyze_connected_components(
            legacy, source_bytes, part_id,
            component_id=result["components"][0]["component_id"], face_offset=1,
        )
        self.assertEqual(detail["selected_component"]["face_ids"], [])
        self.assertIsNone(detail["selected_component"]["next_face_offset"])

    def test_pagination_arguments_require_valid_targets_and_ranges(self):
        asset, source_bytes, part_id = imported_mesh(
            [[0, 0, 0], [1, 0, 0], [0, 1, 0]], [[0, 1, 2]],
        )
        with self.assertRaisesRegex(WorldError, "face_offset requires component_id"):
            analyze_connected_components(asset, source_bytes, part_id, face_offset=1)
        with self.assertRaisesRegex(WorldError, "component_limit"):
            analyze_connected_components(asset, source_bytes, part_id, component_limit=257)
        with self.assertRaisesRegex(WorldError, "unknown component_id"):
            analyze_connected_components(asset, source_bytes, part_id, component_id="missing")

    def test_triangle_budget_is_bounded_by_the_importer_face_cap(self):
        asset, source_bytes, part_id = imported_mesh(
            [[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0]],
            [[0, 1, 2], [1, 3, 2]],
        )
        with self.assertRaisesRegex(WorldError, "exceeds triangle_budget"):
            analyze_connected_components(asset, source_bytes, part_id, triangle_budget=1)

        result = analyze_connected_components(
            asset, source_bytes, part_id, triangle_budget=2,
        )
        self.assertEqual(result["candidate_face_count"], 2)
        self.assertEqual(result["triangle_budget"], 2)
        maximum = analyze_connected_components(
            asset, source_bytes, part_id, triangle_budget=MAX_TRIANGLES,
        )
        self.assertEqual(maximum["triangle_budget"], MAX_TRIANGLES)
        with self.assertRaisesRegex(WorldError, "triangle_budget must be an integer"):
            analyze_connected_components(asset, source_bytes, part_id, triangle_budget=MAX_TRIANGLES + 1)


if __name__ == "__main__":
    unittest.main()
