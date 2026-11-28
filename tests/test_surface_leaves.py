from io import BytesIO
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
import trimesh

from angrid.application.session import Session
from angrid.importers import import_model
from angrid.geometry.assets.voxel_assets import (
    _asset_digest, iter_asset_voxels, read_octree_node, validate_voxel_asset,
)
from angrid.geometry.editing.refinement import refine_boundary_leaf
from angrid.geometry.assets.source_mesh import MAX_SURFACE_PAGE_SIZE
from angrid.core.errors import WorldError
from angrid.core.world import read_json


ROOT = Path(__file__).resolve().parents[1]
MODEL = ROOT / "competition" / "AI-Geometry-Models" / "GLTF" / "AI_Geometry_Input.glb"
EMPTY = ROOT / "examples" / "m1" / "empty.json"


def _triangle_intersects_box(triangle, lower, upper):
    center = (lower + upper) / 2
    half_size = (upper - lower) / 2
    points = triangle - center
    edges = [points[(index + 1) % 3] - points[index] for index in range(3)]
    axes = [*np.eye(3), np.cross(edges[0], edges[1])]
    axes.extend(np.cross(edge, axis) for edge in edges for axis in np.eye(3))

    for axis in axes:
        if np.dot(axis, axis) <= 1e-28:
            continue
        projections = points @ axis
        radius = half_size @ np.abs(axis)
        tolerance = 1e-12 * max(1.0, float(radius), float(np.max(np.abs(projections))))
        if projections.min() > radius + tolerance or projections.max() < -radius - tolerance:
            return False
    return True


class SurfaceLeafTests(unittest.TestCase):
    def test_boundary_leaf_returns_asset_local_source_triangle_candidates(self):
        session = Session(read_json(EMPTY))
        self.addCleanup(session.close)
        imported = session.invoke("import_model", {
            "source_path": str(MODEL), "voxel_size_m": .25, "part_ids": ["A002"],
        }, expected_revision=0)
        self.assertEqual(imported["status"], "ok", imported)

        asset_ref = imported["result"]["asset_ref"]
        manifest = session._store.get_asset(asset_ref)
        part = manifest["parts"][0]
        tree = part["octree"]
        boundary_nodes = [node for node in tree["nodes"] if node.get("state") == "boundary"]
        self.assertTrue(boundary_nodes)
        self.assertTrue(all(node.get("surface_refs") for node in boundary_nodes))
        self.assertLessEqual(sum(len(node["surface_refs"]) for node in boundary_nodes), 2_000_000)
        self.assertLessEqual(max(len(node["surface_refs"]) for node in boundary_nodes), 4_096)

        leaf = boundary_nodes[0]
        result = session.invoke("read_geometry_asset", {
            "asset_ref": asset_ref, "part_id": part["part_id"],
            "depth": leaf["depth"], "morton": leaf["morton"],
        })
        self.assertEqual(result["status"], "ok", result)
        node = result["result"]["node"]
        surface = node["surface"]
        self.assertEqual(surface["representation"], "source_triangle_candidates")
        self.assertEqual(surface["coordinate_space"], "asset_local")
        self.assertEqual(surface["method"], "subtriangle_aabb_overlap_v2")
        self.assertEqual(surface["coverage_status"], "conservative_candidate_cover")
        self.assertEqual(surface["surface_refs_count"], len(leaf["surface_refs"]))
        self.assertTrue(surface["page_complete"])
        self.assertIsNone(surface["next_offset"])
        self.assertEqual(surface["face_ids"], leaf["surface_refs"])
        self.assertLess(len(json.dumps(result["result"], separators=(",", ":"))), 64 * 1024)

        scene = trimesh.load_scene(MODEL, file_type="glb", resolver={},
                                   merge_primitives=True, skip_materials=True, process=False)
        mesh = scene.geometry[part["source_mesh"]].copy()
        mesh.apply_transform(np.asarray(part["source_node_to_scene"]).reshape((4, 4)))
        mesh.apply_transform(np.asarray(manifest["source"]["source_to_asset"]).reshape((4, 4)))
        mesh.merge_vertices(merge_tex=True, merge_norm=True)
        expected = mesh.triangles[np.asarray(surface["face_ids"], dtype=np.int64)]
        np.testing.assert_allclose(surface["triangles_m"], expected, rtol=0, atol=1e-12)

        without_surface = session.invoke("read_geometry_asset", {
            "asset_ref": asset_ref, "part_id": part["part_id"],
            "depth": leaf["depth"], "morton": leaf["morton"], "include_surface": False,
        })
        self.assertEqual(without_surface["status"], "ok", without_surface)
        self.assertNotIn("surface", without_surface["result"]["node"])

    def test_coarse_high_triangle_count_leaf_can_page_all_candidates(self):
        session = Session(read_json(EMPTY))
        self.addCleanup(session.close)
        imported = session.invoke("import_model", {
            "source_path": str(MODEL), "voxel_size_m": .4,
        }, expected_revision=0)
        self.assertEqual(imported["status"], "ok", imported)
        asset_ref = imported["result"]["asset_ref"]
        manifest = session._store.get_asset(asset_ref)
        target = next(
            (part, node)
            for part in manifest["parts"]
            for node in part["octree"]["nodes"]
            if len(node.get("surface_refs", [])) > MAX_SURFACE_PAGE_SIZE
        )
        part, leaf = target
        references = leaf["surface_refs"]
        pages = []
        offset = 0
        while True:
            result = session.invoke("read_geometry_asset", {
                "asset_ref": asset_ref, "part_id": part["part_id"],
                "depth": leaf["depth"], "morton": leaf["morton"],
                "surface_offset": offset, "surface_limit": MAX_SURFACE_PAGE_SIZE,
            })
            self.assertEqual(result["status"], "ok", result)
            surface = result["result"]["node"]["surface"]
            self.assertEqual(surface["surface_refs_count"], len(references))
            self.assertEqual(len(surface["face_ids"]), len(surface["triangles_m"]))
            self.assertLess(len(json.dumps(result["result"], separators=(",", ":"))), 64 * 1024)
            pages.extend(surface["face_ids"])
            self.assertEqual(surface["coverage_status"], "conservative_candidate_cover")
            if surface["page_complete"]:
                self.assertIsNone(surface["next_offset"])
                break
            self.assertEqual(surface["next_offset"], offset + len(surface["face_ids"]))
            offset = surface["next_offset"]

        self.assertEqual(pages, references)

    def test_every_triangle_intersecting_a_boundary_leaf_is_referenced(self):
        asset, _ = import_model("GLTF/AI_Geometry_Input.glb", voxel_size_m=.25, part_ids=["A002"])
        part = asset["parts"][0]
        tree = part["octree"]
        nodes = {(node["depth"], node["morton"]): node for node in tree["nodes"]}

        scene = trimesh.load_scene(MODEL, file_type="glb", resolver={},
                                   merge_primitives=True, skip_materials=True, process=False)
        mesh = scene.geometry[part["source_mesh"]].copy()
        mesh.apply_transform(np.asarray(part["source_node_to_scene"]).reshape((4, 4)))
        mesh.apply_transform(np.asarray(asset["source"]["source_to_asset"]).reshape((4, 4)))
        mesh.merge_vertices(merge_tex=True, merge_norm=True)

        checked_cells = 0
        for part_id, state, origin, width, depth, morton in iter_asset_voxels(
                asset, include_address=True):
            if part_id != part["part_id"] or state != "boundary":
                continue
            node = nodes[(depth, morton)]
            references = set(node["surface_refs"])
            lower = np.asarray(origin, dtype=float)
            upper = lower + width
            for face_id, triangle in enumerate(mesh.triangles):
                if _triangle_intersects_box(triangle, lower, upper):
                    self.assertIn(face_id, references,
                                  f"face {face_id} intersects leaf {(depth, morton)} without a reference")
            checked_cells += 1

        self.assertGreater(checked_cells, 0)

    def test_refining_a_boundary_leaf_rechecks_children_from_source_geometry(self):
        source_bytes = trimesh.Scene(trimesh.creation.icosphere(subdivisions=1)).export(file_type="glb")
        with TemporaryDirectory(dir=MODEL.parent) as directory:
            source_path = Path(directory) / "refine-sphere.glb"
            source_path.write_bytes(source_bytes)
            asset, source_bytes = import_model(str(source_path), voxel_size_m=.25)
        part = asset["parts"][0]
        scene = trimesh.load_scene(BytesIO(source_bytes), file_type="glb", resolver={},
                                   merge_primitives=True, skip_materials=True, process=False)
        mesh = scene.geometry[part["source_mesh"]].copy()
        mesh.apply_transform(np.asarray(part["source_node_to_scene"]).reshape((4, 4)))
        mesh.apply_transform(np.asarray(asset["source"]["source_to_asset"]).reshape((4, 4)))
        mesh.merge_vertices(merge_tex=True, merge_norm=True)

        tree = part["octree"]
        parent = None
        surface_free_parent = None
        for candidate in tree["nodes"]:
            if candidate.get("state") != "boundary":
                continue
            coordinate = [0, 0, 0]
            for level in range(candidate["depth"]):
                octant = (candidate["morton"] >> (3 * (candidate["depth"] - level - 1))) & 7
                coordinate = [coordinate[0] * 2 + (octant & 1),
                              coordinate[1] * 2 + ((octant >> 1) & 1),
                              coordinate[2] * 2 + ((octant >> 2) & 1)]
            width = tree["root_size_m"] / (2 ** candidate["depth"])
            lower = np.asarray(tree["origin_m"]) + np.asarray(coordinate) * width
            child_width = width / 2
            intersecting_children = 0
            for octant in range(8):
                child_lower = lower + child_width * np.asarray([
                    octant & 1, (octant >> 1) & 1, (octant >> 2) & 1,
                ])
                child_upper = child_lower + child_width
                if any(_triangle_intersects_box(triangle, child_lower, child_upper)
                       for triangle in mesh.triangles[candidate["surface_refs"]]):
                    intersecting_children += 1
            if intersecting_children == 0 and surface_free_parent is None:
                surface_free_parent = candidate
            if 0 < intersecting_children < 8:
                parent = candidate
            if parent is not None and surface_free_parent is not None:
                break
        self.assertIsNotNone(parent)
        self.assertIsNotNone(surface_free_parent)

        refined = refine_boundary_leaf(
            asset, source_bytes, part["part_id"], parent["depth"], parent["morton"]
        )
        self.assertNotEqual(refined["asset_ref"], asset["asset_ref"])
        self.assertEqual(parent["state"], "boundary")
        validate_voxel_asset(refined)
        refined_part = refined["parts"][0]
        tree = refined_part["octree"]
        node_by_key = {(node["depth"], node["morton"]): node for node in tree["nodes"]}
        parent_after = node_by_key[(parent["depth"], parent["morton"])]
        self.assertIn("child_mask", parent_after)
        self.assertNotIn("state", parent_after)
        self.assertEqual(tree["finest_cell_size_m"], tree["cell_size_m"] / 2)
        self.assertEqual(refined["finest_cell_size_m"], tree["finest_cell_size_m"])

        children = [node_by_key.get((parent["depth"] + 1, parent["morton"] * 8 + octant))
                    for octant in range(8)]
        boundary_children = [node for node in children if node and node.get("state") == "boundary"]
        self.assertTrue(boundary_children)
        self.assertLess(len(boundary_children), 8)
        self.assertTrue(all(node.get("surface_refs") for node in boundary_children))
        self.assertTrue(all(node.get("state") in {"boundary", "solid", "unknown"}
                            for node in children if node))

        for child in boundary_children:
            coordinate = [0, 0, 0]
            for level in range(child["depth"]):
                octant = (child["morton"] >> (3 * (child["depth"] - level - 1))) & 7
                coordinate = [coordinate[0] * 2 + (octant & 1),
                              coordinate[1] * 2 + ((octant >> 1) & 1),
                              coordinate[2] * 2 + ((octant >> 2) & 1)]
            width = tree["root_size_m"] / (2 ** child["depth"])
            lower = np.asarray(tree["origin_m"]) + np.asarray(coordinate) * width
            upper = lower + width
            references = set(child["surface_refs"])
            for face_id, triangle in enumerate(mesh.triangles):
                if _triangle_intersects_box(triangle, lower, upper):
                    self.assertIn(face_id, references)

        next_parent = boundary_children[0]
        refined_twice = refine_boundary_leaf(
            refined, source_bytes, part["part_id"], next_parent["depth"], next_parent["morton"]
        )
        self.assertEqual(refined_twice["parts"][0]["octree"]["max_depth"], tree["max_depth"] + 1)
        self.assertEqual(refined_twice["finest_cell_size_m"], tree["finest_cell_size_m"] / 2)
        validate_voxel_asset(refined_twice)

        surface_free_refined = refine_boundary_leaf(
            asset, source_bytes, part["part_id"], surface_free_parent["depth"],
            surface_free_parent["morton"],
        )
        surface_free_nodes = {
            (node["depth"], node["morton"]): node
            for node in surface_free_refined["parts"][0]["octree"]["nodes"]
        }
        replacement = surface_free_nodes[(surface_free_parent["depth"], surface_free_parent["morton"])]
        self.assertIn(replacement.get("state"), {"solid", "empty", "unknown"})
        self.assertNotIn("child_mask", replacement)

    def test_refinement_requires_a_certified_candidate_cover(self):
        asset, source_bytes = import_model(
            "GLTF/AI_Geometry_Input.glb", voxel_size_m=.25, part_ids=["A002"]
        )
        legacy = deepcopy(asset)
        part = legacy["parts"][0]
        part["surface_evidence"] = {
            "representation": "source_triangle_candidates",
            "method": "voxel_subdivision_vertex_hits_v1",
            "face_index_space": "normalized_part_triangle_order",
            "coordinate_space": "asset_local",
        }
        legacy["asset_ref"] = _asset_digest(legacy)
        parent = next(node for node in part["octree"]["nodes"] if node.get("state") == "boundary")

        with self.assertRaisesRegex(WorldError, "conservative source-surface coverage"):
            refine_boundary_leaf(legacy, source_bytes, part["part_id"],
                                 parent["depth"], parent["morton"])

    def test_open_surface_refinement_keeps_unobserved_children_unknown(self):
        scene = trimesh.Scene(trimesh.Trimesh(
            vertices=[[0, 0, 0], [1, .2, .3], [.15, 1, .4]],
            faces=[[0, 1, 2]], process=False,
        ))
        source_bytes = scene.export(file_type="glb")
        with TemporaryDirectory(dir=MODEL.parent) as directory:
            source_path = Path(directory) / "open-triangle.glb"
            source_path.write_bytes(source_bytes)
            asset, _ = import_model(str(source_path), voxel_size_m=.25)

        part = asset["parts"][0]
        self.assertFalse(part["closed_mesh"])
        mesh_scene = trimesh.load_scene(BytesIO(source_bytes), file_type="glb", resolver={},
                                        merge_primitives=True, skip_materials=True, process=False)
        mesh = mesh_scene.geometry[part["source_mesh"]].copy()
        mesh.apply_transform(np.asarray(part["source_node_to_scene"]).reshape((4, 4)))
        mesh.apply_transform(np.asarray(asset["source"]["source_to_asset"]).reshape((4, 4)))
        mesh.merge_vertices(merge_tex=True, merge_norm=True)
        tree = part["octree"]
        parent = None
        for candidate in tree["nodes"]:
            if candidate.get("state") != "boundary":
                continue
            coordinate = [0, 0, 0]
            for level in range(candidate["depth"]):
                octant = (candidate["morton"] >> (3 * (candidate["depth"] - level - 1))) & 7
                coordinate = [coordinate[0] * 2 + (octant & 1),
                              coordinate[1] * 2 + ((octant >> 1) & 1),
                              coordinate[2] * 2 + ((octant >> 2) & 1)]
            width = tree["root_size_m"] / (2 ** candidate["depth"])
            lower = np.asarray(tree["origin_m"]) + np.asarray(coordinate) * width
            child_width = width / 2
            intersections = 0
            for octant in range(8):
                child_lower = lower + child_width * np.asarray([
                    octant & 1, (octant >> 1) & 1, (octant >> 2) & 1,
                ])
                if any(_triangle_intersects_box(triangle, child_lower, child_lower + child_width)
                       for triangle in mesh.triangles[candidate["surface_refs"]]):
                    intersections += 1
            if 0 < intersections < 8:
                parent = candidate
                break
        self.assertIsNotNone(parent)
        refined = refine_boundary_leaf(asset, source_bytes, part["part_id"],
                                       parent["depth"], parent["morton"])
        refined_part = refined["parts"][0]
        self.assertEqual(refined_part["octree"]["default_leaf_state"], "unknown")
        refined_nodes = {(node["depth"], node["morton"]): node
                         for node in refined_part["octree"]["nodes"]}
        parent_after = refined_nodes[(parent["depth"], parent["morton"])]
        self.assertIn("child_mask", parent_after)

        child_states = []
        for octant in range(8):
            address = (parent["depth"] + 1, parent["morton"] * 8 + octant)
            if parent_after["child_mask"] & (1 << octant):
                child_states.append(refined_nodes[address]["state"])
            else:
                child_states.append("unknown")
        self.assertIn("boundary", child_states)
        self.assertIn("unknown", child_states)
        validate_voxel_asset(refined)

    def test_older_occupancy_only_asset_still_resolves(self):
        asset, _ = import_model("GLTF/AI_Geometry_Input.glb", voxel_size_m=.25, part_ids=["A002"])
        legacy = json.loads(json.dumps(asset))
        for part in legacy["parts"]:
            part.pop("surface_evidence", None)
            for node in part["octree"]["nodes"]:
                node.pop("surface_refs", None)
        legacy["asset_ref"] = _asset_digest(legacy)
        validate_voxel_asset(legacy)

        leaf = next(node for node in legacy["parts"][0]["octree"]["nodes"]
                    if node.get("state") == "boundary")
        result = read_octree_node(legacy, "A002", leaf["depth"], leaf["morton"])
        self.assertEqual(result["node"]["state"], "boundary")
        self.assertNotIn("surface_refs", result["node"])
        self.assertNotIn("surface_refs_count", result["node"])

    def test_surface_candidates_survive_database_reopen_and_record_archive(self):
        initial = read_json(EMPTY)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "surface.sqlite3"
            session = Session(initial, db_path=path)
            imported = session.invoke("import_model", {
                "source_path": str(MODEL), "voxel_size_m": .25, "part_ids": ["A002"],
            }, expected_revision=0)
            asset_ref = imported["result"]["asset_ref"]
            session.invoke("instantiate_geometry_asset", {
                "base_version": 0, "entity_id": "surface-test", "asset_ref": asset_ref,
                "translation_m": [0, 0, 0],
            }, expected_revision=session.revision)
            manifest = session._store.get_asset(asset_ref)
            part = manifest["parts"][0]
            leaf = next(node for node in part["octree"]["nodes"] if node.get("state") == "boundary")
            args = {"asset_ref": asset_ref, "part_id": part["part_id"],
                    "depth": leaf["depth"], "morton": leaf["morton"]}
            expected = session.invoke("read_geometry_asset", args)["result"]
            archive = deepcopy(session.record)
            session.close()

            reopened = Session.from_record(initial, db_path=path)
            self.assertEqual(reopened.invoke("read_geometry_asset", args)["result"], expected)
            reopened.close()

            copied = Session.from_record(archive)
            self.assertEqual(copied.invoke("read_geometry_asset", args)["result"], expected)
            copied.close()


if __name__ == "__main__":
    unittest.main()
