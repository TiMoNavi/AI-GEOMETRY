from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import trimesh

from angrid.application.session import Session
from angrid.importers.gltf import MODEL_ROOT
from angrid.geometry.queries.projected_distance import query_projected_distance
from angrid.core.world import read_json


ROOT = Path(__file__).resolve().parents[1]
EMPTY = ROOT / "examples" / "m1" / "empty.json"


def import_mesh(session, mesh, *, voxel_size_m=0.25):
    with TemporaryDirectory(dir=MODEL_ROOT) as directory:
        source_path = Path(directory) / "projection-tool-test.glb"
        source_path.write_bytes(trimesh.Scene(mesh).export(file_type="glb"))
        imported = session.invoke("import_model", {
            "source_path": str(source_path), "voxel_size_m": voxel_size_m,
        }, expected_revision=session.revision)
    if imported["status"] != "ok":
        raise AssertionError(imported)
    asset_ref = imported["result"]["asset_ref"]
    placed = session.invoke("instantiate_geometry_asset", {
        "base_version": session.world["version"], "asset_ref": asset_ref,
        "entity_id": "measured", "translation_m": [4, -2, 1],
    }, expected_revision=session.revision)
    if placed["status"] != "ok":
        raise AssertionError(placed)
    return asset_ref, session._store.get_asset(asset_ref)


class GeometryProjectionToolTests(unittest.TestCase):
    def setUp(self):
        self.session = Session(read_json(EMPTY))
        self.addCleanup(self.session.close)

    def measure(self, **args):
        return self.session.invoke("geometry-measure-projection-distance", args)

    def test_indexed_projection_uses_persisted_faces_for_area(self):
        import_mesh(self.session, trimesh.creation.box(extents=[2, 2, 2]))
        args = {"entity_id": "measured", "surface_policy": "indexed_only"}
        response = self.session.invoke("geometry-measure-projection", args)
        self.assertEqual(response["status"], "ok", response.get("error"))
        result = response["result"]
        self.assertAlmostEqual(result["projected_area_m2"], 4)
        self.assertEqual(result["geometry_basis"], "indexed_surface_triangles")
        self.assertEqual(result["geometry_reads"]["source_blob_reads"], 0)
        self.assertGreater(result["geometry_reads"]["indexed_surface_face_reads"], 0)

    def test_boundary_removes_shared_diagonals_and_respects_budget_and_equality(self):
        _, asset = import_mesh(self.session, trimesh.creation.box(extents=[4, 1, 4]),
                               voxel_size_m=1)
        box = asset["parts"][0]["bounds_m"]
        x, y = box["min"][0] + 4, box["min"][1] - 2
        args = dict(entity_id="measured", gate_segment_m=[[x + 1, y + 2], [x + 3, y + 2]],
                    threshold_m=1)
        region = self.measure(**args)["result"]
        self.assertEqual(region["distance_interval_m"], [0, 0])
        rim = self.measure(**args, projection_target="boundary")["result"]
        self.assertEqual(rim["distance_interval_m"], [1, 1])
        self.assertTrue(rim["meets_threshold"])
        self.assertIn("boundary_point_xy_m", rim["witness"])
        incomplete = self.measure(**args, projection_target="boundary", triangle_budget=1)["result"]
        self.assertEqual(incomplete["stop_reason"], "boundary_overlay_budget_reached")
        self.assertIsNone(incomplete["meets_threshold"])
        self.assertIsNone(incomplete["witness"])

    def test_hole_rim_and_containment_use_requested_instance_history(self):
        def write(name, **args):
            result = self.session.invoke(name, args, expected_revision=self.session.revision)
            self.assertEqual(result["status"], "ok", result.get("error"))
            return result["result"]

        ref = write("geometry-create-plate")["asset_ref"]
        for name in ("workpiece", "support"):
            write("instantiate_geometry_asset", asset_ref=ref, entity_id=name, translation_m=[0, 0, 0],
                  base_version=self.session.world["version"])
        query = dict(entity_id="workpiece", container_entity_id="support")
        def check(**snapshot):
            reply = self.session.invoke("geometry-query-projection-containment", {**query, **snapshot})
            self.assertEqual(reply["status"], "ok", reply.get("error"))
            return reply["result"]
        step = self.session.head
        self.assertTrue(check()["contained"])
        write("geometry-edit-plate-hole", entity_id="support", width_m=.03125,
              base_version=self.session.world["version"])
        punctured = check()
        self.assertFalse(punctured["contained"])
        self.assertAlmostEqual(punctured["outside_area_m2"], .03125 ** 2)
        self.assertEqual(punctured["outside_witness_uv_m"], [.0625, .0625])
        self.assertTrue(check(step=step)["contained"])
        for snapshot in ({}, {"step": step}):
            original = check(**snapshot)
            indexed = check(surface_policy="indexed_only", **snapshot)
            for key in ("contained", "outside_area_m2", "outside_witness_uv_m"):
                self.assertEqual(original[key], indexed[key])
            self.assertEqual(indexed["geometry_reads"]["source_blob_reads"], 0)
            self.assertEqual(indexed["geometry_reads"]["indexed_node_lookups"], 0)
            self.assertGreater(indexed["geometry_reads"]["indexed_surface_face_reads"], 0)
        hit = self.measure(entity_id="support", projection_target="boundary", threshold_m=0,
                           gate_segment_m=[[.0390625, .0625], [.0390625, .0625]])["result"]
        self.assertEqual(hit["distance_interval_m"], [.0078125, .0078125])

    def test_group_of_parts_dissolves_the_internal_seam(self):
        scene = trimesh.Scene()
        for name, x in (("left", 0), ("right", 2), ("remote", 6)):
            box = trimesh.creation.box(extents=[2, 1, 4])
            box.apply_translation([x, 0, 0])
            scene.add_geometry(box, node_name=name)
        _, asset = import_mesh(self.session, scene, voxel_size_m=1)
        left = next(part for part in asset["parts"] if part["part_id"] == "left")
        seam = left["bounds_m"]["max"][0] + 4
        y = left["bounds_m"]["min"][1] - 2 + 2
        args = dict(entity_id="measured", gate_segment_m=[[seam, y], [seam, y]],
                    projection_target="boundary", threshold_m=2)
        self.assertEqual(self.measure(**args, part_id="left")["result"]["distance_interval_m"], [0, 0])
        both = self.measure(**args, part_ids=["left", "right"])["result"]
        self.assertEqual(both["part_ids"], ["left", "right"])
        self.assertEqual(both["distance_interval_m"], [2, 2])
        self.assertTrue(both["meets_threshold"])
        self.assertEqual(self.measure(**args, part_id="left", part_ids=["right"])["status"], "failed")

    def test_indexed_containment_opens_only_faces_near_subject_on_a_large_container(self):
        _, asset = import_mesh(self.session, trimesh.creation.icosphere(subdivisions=2), voxel_size_m=.125)
        bounds = asset["parts"][0]["bounds_m"]
        center = [(a + b) / 2 + t for a, b, t in zip(bounds["min"], bounds["max"], [4, -2, 1])]
        plate = self.session.invoke("geometry-create-plate", {}, expected_revision=self.session.revision)
        placed = self.session.invoke("instantiate_geometry_asset", {
            "asset_ref": plate["result"]["asset_ref"], "base_version": self.session.world["version"],
            "entity_id": "probe", "translation_m": center}, expected_revision=self.session.revision)
        self.assertEqual(placed["status"], "ok", placed)
        args = {"entity_id": "probe", "container_entity_id": "measured"}
        op = "geometry-query-projection-containment"
        source = self.session.invoke(op, args)["result"]
        indexed = self.session.invoke(op, {**args, "surface_policy": "indexed_only"})["result"]
        self.assertTrue(source["contained"])
        self.assertEqual(indexed["contained"], source["contained"])
        self.assertEqual(indexed["geometry_reads"]["source_blob_reads"], 0)
        container = indexed["container"]
        costs = container["traversal"]
        self.assertGreater(costs["octree_cells_pruned"], 0)
        self.assertLess(costs["source_triangles_projected"], container["source_triangle_count"])

    def test_tool_binds_requested_snapshot_and_applies_instance_translation(self):
        asset_ref, asset = import_mesh(self.session, trimesh.creation.box(extents=[2, 2, 2]))
        self.assertTrue(asset_ref.startswith("sha256:"))
        bounds = asset["parts"][0]["bounds_m"]
        gate_y = bounds["max"][1] - 2 + 1
        gate_start_x = bounds["min"][0] + 4 + 4 + .25
        gate_end_x = bounds["max"][0] + 4 + 4 - .25
        gate = [[gate_start_x, gate_y], [gate_end_x, gate_y]]

        initial = self.measure(
            branch="main", step=1, entity_id="measured",
            gate_segment_m=gate, threshold_m=1,
        )
        self.assertEqual(initial["status"], "ok", initial)
        self.assertEqual(initial["result"]["world_version"], 1)
        self.assertGreater(initial["result"]["distance_interval_m"][0], 1)
        self.assertTrue(initial["result"]["meets_threshold"])

        moved = self.session.invoke("translate", {
            "base_version": self.session.world["version"], "ids": ["measured"],
            "unit": "m", "delta": [4, 0, 0],
        }, expected_revision=self.session.revision)
        self.assertEqual(moved["status"], "ok", moved)
        current = self.measure(
            branch="main", step=2, entity_id="measured",
            gate_segment_m=gate, threshold_m=1,
        )
        self.assertEqual(current["status"], "ok", current)
        result = current["result"]
        self.assertEqual(result["world_version"], 2)
        self.assertEqual(result["translation_m"], [8, -2, 1])
        self.assertEqual(result["distance_interval_m"], [1, 1])
        self.assertTrue(result["meets_threshold"])
        self.assertEqual(result["predicate"], "distance_at_least_threshold_inclusive")
        self.assertTrue(result["source_complete"])
        self.assertEqual(result["source_completeness_basis"],
                         "hash_verified_source_mesh_all_faces")
        self.assertIn(result["witness"]["part_id"], result["part_ids"])
        self.assertIsInstance(result["witness"]["source_face_id"], int)

        selected_part = self.measure(
            branch="main", step=2, entity_id="measured", part_id=asset["parts"][0]["part_id"],
            gate_segment_m=gate, threshold_m=1,
        )
        self.assertEqual(selected_part["status"], "ok", selected_part)
        self.assertEqual(selected_part["result"]["part_ids"], [asset["parts"][0]["part_id"]])
        self.assertEqual(selected_part["result"]["distance_interval_m"], [1, 1])

    def test_triangle_budget_returns_a_conservative_undetermined_interval(self):
        triangles = [
            [[30, 0, 100], [60, 0, 70], [60, 0, 65]],
            [[50, 0, 99.5], [51, 0, 99.5], [50, 0, 98.5]],
        ]
        vertices = [vertex for triangle in triangles for vertex in triangle]
        mesh = trimesh.Trimesh(
            vertices=vertices, faces=[[0, 1, 2], [3, 4, 5]], process=False,
        )
        import_mesh(self.session, mesh, voxel_size_m=10)

        response = self.measure(
            branch="main", step=1, entity_id="measured",
            gate_segment_m=[[24, -2], [25, -2]], threshold_m=10,
            triangle_budget=1,
        )

        self.assertEqual(response["status"], "ok", response)
        result = response["result"]
        lower, upper = result["distance_interval_m"]
        self.assertLessEqual(lower, 1)
        self.assertGreater(upper, 10)
        self.assertTrue(result["source_complete"])
        self.assertIsNone(result["meets_threshold"])
        self.assertEqual(result["verdict"], "undetermined")
        self.assertEqual(result["triangles_tested"], 1)
        self.assertEqual(result["stop_reason"], "triangle_budget_reached")

    def test_incomplete_triangle_subset_does_not_claim_a_positive_lower_bound(self):
        triangle = [[0, 2, 0], [1, 2, 0], [0, 3, 1]]
        result = query_projected_distance(
            [triangle], [4], [[0, 0], [1, 0]], .5, source_complete=False,
        )

        self.assertEqual(result["distance_interval_m"], [0, 2])
        self.assertIsNone(result["meets_threshold"])
        self.assertEqual(result["verdict"], "undetermined")
        self.assertEqual(result["source_completeness_basis"], "caller_assertion")

    def test_rotated_projected_tree_matches_full_mesh_and_prunes_faces(self):
        from angrid.core.rotation import rotate_vector
        from angrid.geometry.assets.source_mesh import load_source_part_mesh

        mesh = trimesh.creation.icosphere(subdivisions=2)
        mesh.apply_scale([3, 1, .5])
        _, asset = import_mesh(self.session, mesh, voxel_size_m=.25)
        rotate = self.session.invoke("geometry-rotate", {
            "base_version": self.session.world["version"], "ids": ["measured"],
            "pivot_m": [4, -2, 1], "axis": "y", "angle_deg": 90,
        }, expected_revision=self.session.revision)
        self.assertEqual(rotate["status"], "ok", rotate)
        part = asset["parts"][0]
        source = load_source_part_mesh(self.session._store.surface_bytes(asset), asset, part)
        triangles = [[rotate_vector((3, 2, -1), v) for v in f] for f in source.triangles.tolist()]
        gate = [[3.75, -1.1], [2.25, -1.4]]
        reference = query_projected_distance(triangles, list(range(len(triangles))), gate, .25,
                                             translation_m=[4, -2, 1], source_complete=True)
        for budget in (1, len(triangles)):
            reply = self.measure(entity_id="measured", gate_segment_m=gate, threshold_m=.25,
                                 triangle_budget=budget)
            self.assertEqual(reply["status"], "ok", reply)
            result = reply["result"]
            self.assertEqual(result["search_method"], "octree")
            self.assertGreater(result["visited_nodes"], 0)
            self.assertLess(result["triangles_preprocessed_for_bounds"], len(triangles))
            self.assertLessEqual(result["triangles_tested"], budget)
            low, high = result["distance_interval_m"]
            self.assertLessEqual(low, reference["distance_interval_m"][0])
            self.assertGreaterEqual(high, reference["distance_interval_m"][1])
        self.assertTrue(result["distance_exact"])
        self.assertEqual(result["distance_interval_m"], reference["distance_interval_m"])
        self.assertEqual(result["meets_threshold"], reference["meets_threshold"])


if __name__ == "__main__":
    unittest.main()
