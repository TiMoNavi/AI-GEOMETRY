import json
import math
import struct
import unittest
from unittest.mock import patch
from pathlib import Path
from uuid import uuid4

from angrid.importers import import_model
from angrid.geometry.assets.voxel_assets import (
    MAX_OCTREE_DEPTH, iter_asset_voxels, read_octree_node, validate_voxel_asset,
)
from angrid.importers.gltf import FIXED_INPUT_MODEL_ROOT, MODEL_ROOT, _source_file
from angrid.geometry.assets.source_mesh import validate_glb_header
from angrid.core.errors import WorldError


SAMPLE_GLB = "GLTF/AI_Geometry_Input.glb"


def _minimal_glb(header):
    body = json.dumps(header, separators=(",", ":")).encode("utf-8")
    body += b" " * (-len(body) % 4)
    return struct.pack("<4sII", b"glTF", 2, 20 + len(body)) + struct.pack("<I4s", len(body), b"JSON") + body


class ModelImporterTests(unittest.TestCase):
    def test_over_budget_batch_reports_one_candidate_before_voxelizing_any_part(self):
        import re
        import trimesh
        from angrid.geometry.io import glb_voxelization as voxel

        scene = trimesh.Scene()
        scene.add_geometry(trimesh.creation.box(extents=[.01, .01, .01]), node_name="first")
        scene.add_geometry(trimesh.creation.box(extents=[1, 1, 1]), node_name="last")
        source = scene.export(file_type="glb")
        with patch.object(voxel, "MAX_PART_GRID_CELLS", 2500):
            with patch.object(voxel, "_voxelize_mesh") as build:
                with self.assertRaisesRegex(WorldError, "last: voxel grid") as caught:
                    voxel.voxelize_glb(source, .01)
                build.assert_not_called()
            pitch = float(re.search(r"Try voxel_size_m=([\d.e+-]+)", str(caught.exception))[1])
            asset = voxel.voxelize_glb(source, pitch)
            self.assertEqual(asset["voxel_size_m"], pitch)
            self.assertEqual(asset["import_report"]["part_count"], 2)

    def test_default_part_selection_imports_the_complete_sample(self):
        asset, source = import_model(SAMPLE_GLB, voxel_size_m=0.4, part_ids=None)

        self.assertEqual(len(source), (MODEL_ROOT / SAMPLE_GLB).stat().st_size)
        self.assertEqual(asset["import_report"]["part_count"], 18)
        self.assertEqual(asset["import_report"]["triangle_count"], 18402)
        self.assertEqual(asset["source"]["format"], "glTF 2.0 binary")
        self.assertEqual(asset["up_axis"], "Z")
        self.assertEqual(len(asset["source"]["source_to_asset"]), 16)
        validate_voxel_asset(asset)

    def test_selected_cube_is_watertight_and_recursively_addressable(self):
        asset, _ = import_model(SAMPLE_GLB, voxel_size_m=0.25, part_ids=["A002"])
        part = asset["parts"][0]
        tree = part["octree"]

        self.assertEqual(part["source_node"], "A002")
        self.assertTrue(part["closed_mesh"])
        self.assertEqual(tree["default_leaf_state"], "empty")
        self.assertLessEqual(tree["max_depth"], MAX_OCTREE_DEPTH)
        leaves = list(iter_asset_voxels(asset))
        covered_cells = sum(2 ** (3 * (tree["max_depth"] - round(
            math.log2(tree["root_size_m"] / width)
        ))) for _, _, _, width in leaves)
        self.assertEqual(covered_cells, tree["occupied_cells"])
        self.assertEqual({state for _, state, _, _ in leaves}, {"solid", "boundary"})
        self.assertGreater(tree["boundary_cells"], 0)
        self.assertEqual(part["bounds_m"]["min"], [0.0, 0.0, 0.0])
        self.assertEqual(asset["source"]["source_to_asset"][0], 1)
        self.assertEqual(asset["source"]["source_to_asset"][5], 0)
        self.assertEqual(asset["source"]["source_to_asset"][6], -1)
        root = read_octree_node(asset, "A002")
        self.assertEqual(root["node"]["state"], "branch")
        self.assertEqual([child["morton"] for child in root["children"]], list(range(8)))
        solid = next(node for node in tree["nodes"] if node.get("state") == "solid"
                     and node["depth"] < tree["max_depth"])
        covered = read_octree_node(asset, "A002", solid["depth"] + 1, solid["morton"] * 8 + 2)
        self.assertEqual((covered["node"]["depth"], covered["node"]["morton"]),
                         (solid["depth"], solid["morton"]))
        self.assertTrue(covered["node"]["stored"])
        self.assertEqual(covered["children"], [])
        with self.assertRaisesRegex(WorldError, "depth"):
            read_octree_node(asset, "A002", tree["max_depth"] + 1, 0)

    def test_open_mesh_keeps_unknown_space_and_composes_node_hierarchy(self):
        import trimesh

        identifier = uuid4().hex
        path = MODEL_ROOT / f"_test_{identifier}.glb"
        scene = trimesh.Scene()
        scene.geometry["triangle"] = trimesh.Trimesh(
            vertices=[[0, 0, 0], [1, 0, 0], [0, 1, 0]], faces=[[0, 1, 2]], process=False
        )
        base = scene.graph.base_frame
        scene.graph.update(frame_to="parent", frame_from=base,
                           matrix=trimesh.transformations.translation_matrix([1, 2, 3]))
        scene.graph.update(frame_to="mesh-node", frame_from="parent", geometry="triangle",
                           matrix=trimesh.transformations.translation_matrix([0, 4, 0]))
        path.write_bytes(scene.export(file_type="glb"))
        try:
            asset, _ = import_model(path.name, voxel_size_m=0.25)
        finally:
            path.unlink(missing_ok=True)

        part = asset["parts"][0]
        self.assertEqual(part["source_node"], "mesh-node")
        self.assertEqual(part["source_node_to_scene"][3], 1)
        self.assertEqual(part["source_node_to_scene"][7], 6)
        self.assertFalse(part["closed_mesh"])
        self.assertEqual(part["octree"]["default_leaf_state"], "unknown")
        source_to_asset = asset["source"]["source_to_asset"]
        node_to_scene = part["source_node_to_scene"]
        composed_origin = [
            sum(source_to_asset[row * 4 + column] * node_to_scene[column * 4 + 3]
                for column in range(3)) + source_to_asset[row * 4 + 3]
            for row in range(3)
        ]
        self.assertEqual(composed_origin, [0, 0, 0])
        known = list(iter_asset_voxels(asset))
        with_unknown = list(iter_asset_voxels(asset, include_unknown=True))
        self.assertGreater(len(with_unknown), len(known))
        self.assertEqual({state for _, state, _, _ in known}, {"boundary"})
        self.assertIn("unknown", {state for _, state, _, _ in with_unknown})
        tree = part["octree"]
        root_children = read_octree_node(asset, part["part_id"])["children"]
        absent = next(child for child in root_children if child["state"] == "unknown")
        self.assertFalse(absent["stored"])
        leaf = read_octree_node(asset, part["part_id"], tree["max_depth"],
                                absent["morton"] << (3 * (tree["max_depth"] - 1)))
        self.assertEqual(leaf["node"], absent)
        self.assertEqual(leaf["children"], [])

    def test_closed_but_intersecting_shells_keep_unknown_volume_semantics(self):
        import trimesh

        left = trimesh.creation.box(extents=[1, 1, 1])
        right = trimesh.creation.box(extents=[1, 1, 1])
        right.apply_translation([0.5, 0, 0])
        overlapping = trimesh.util.concatenate([left, right])
        path = MODEL_ROOT / f"_test_{uuid4().hex}.glb"
        path.write_bytes(trimesh.Scene(overlapping).export(file_type="glb"))
        try:
            asset, _ = import_model(path.name, voxel_size_m=0.25)
        finally:
            path.unlink(missing_ok=True)

        part = asset["parts"][0]
        self.assertTrue(part["closed_mesh"])
        self.assertFalse(part["solid_topology"]["volume_classifiable"])
        self.assertEqual(part["solid_topology"]["reason"], "intersecting_or_unresolved_surfaces")
        self.assertEqual(part["occupancy_semantics"], "unknown_volume")
        self.assertEqual(part["octree"]["default_leaf_state"], "unknown")
        self.assertEqual({state for _, state, _, _ in iter_asset_voxels(asset)}, {"boundary"})

    def test_nested_closed_shells_preserve_an_empty_cavity_in_voxel_occupancy(self):
        import trimesh

        outer = trimesh.creation.box(extents=[2, 2, 2])
        inner = trimesh.creation.box(extents=[0.5, 0.5, 0.5])
        mesh = trimesh.util.concatenate([outer, inner])
        path = MODEL_ROOT / f"_test_{uuid4().hex}.glb"
        path.write_bytes(trimesh.Scene(mesh).export(file_type="glb"))
        try:
            # The outer box spans 17³ grid positions, including the inner air.
            # Only occupied positions count towards the import budget.
            with patch("angrid.geometry.io.glb_voxelization.MAX_TOTAL_VOXELS", 17 ** 3 - 1):
                asset, _ = import_model(path.name, voxel_size_m=0.125)
        finally:
            path.unlink(missing_ok=True)

        part = asset["parts"][0]
        self.assertTrue(part["solid_topology"]["volume_classifiable"])
        self.assertEqual(part["solid_topology"]["shell_count"], 2)
        self.assertEqual(part["occupancy_method"], "clear_component_shell_parity_v1")
        self.assertEqual(part["octree"]["default_leaf_state"], "empty")
        for part_id, state, lower, width in iter_asset_voxels(asset):
            if part_id != part["part_id"]:
                continue
            center = [coordinate + width / 2 for coordinate in lower]
            if state == "solid":
                self.assertFalse(all(abs(coordinate - 1.0) < 0.25 for coordinate in center))
        cavity = [state for _, state, lower, width in iter_asset_voxels(asset)
                  if all(lower[axis] <= 1.0 < lower[axis] + width for axis in range(3))]
        self.assertEqual(cavity, [])
        material = [state for _, state, lower, width in iter_asset_voxels(asset)
                    if all(lower[axis] <= point < lower[axis] + width
                           for axis, point in enumerate([1.5, 1.0, 1.0]))]
        self.assertEqual(material, ["solid"])

    def test_glb_container_blocks_external_resources_and_truncation(self):
        header = {"asset": {"version": "2.0"}, "accessors": [], "meshes": []}
        validate_glb_header(_minimal_glb(header))
        with self.assertRaisesRegex(WorldError, "external GLB resources"):
            validate_glb_header(_minimal_glb({**header, "buffers": [{"uri": "../../payload.bin"}]}))
        with self.assertRaises(WorldError):
            validate_glb_header(b"glTF")

    def test_path_policy_and_manifest_hash_are_enforced(self):
        with self.assertRaises(WorldError):
            _source_file(str(MODEL_ROOT.parent / "outside.glb"))
        asset, _ = import_model(SAMPLE_GLB, voxel_size_m=0.5, part_ids=["A002"])
        duplicate_path = MODEL_ROOT / f"_test_{uuid4().hex}.glb"
        duplicate_path.write_bytes((MODEL_ROOT / SAMPLE_GLB).read_bytes())
        try:
            duplicate, _ = import_model(duplicate_path.name, voxel_size_m=0.5, part_ids=["A002"])
        finally:
            duplicate_path.unlink(missing_ok=True)
        self.assertEqual(asset["asset_ref"], duplicate["asset_ref"])
        asset["parts"][0]["octree"]["max_depth"] = MAX_OCTREE_DEPTH + 1
        with self.assertRaisesRegex(WorldError, "content hash"):
            validate_voxel_asset(asset)

    def test_fixed_input_paths_resolve_and_preserve_their_source_uri(self):
        path = FIXED_INPUT_MODEL_ROOT / "B-platform.glb"
        relative = path.relative_to(MODEL_ROOT.parent.parent).as_posix()
        self.assertEqual(_source_file(relative), _source_file(str(path)))
        asset, _ = import_model(relative, voxel_size_m=.5)
        self.assertEqual(asset["source"]["path"], relative)
        self.assertEqual([part["part_id"] for part in asset["parts"]], ["B002"])
        with self.assertRaises(WorldError):
            _source_file(str(FIXED_INPUT_MODEL_ROOT / ".." / ".." / "比赛题目.md"))


if __name__ == "__main__":
    unittest.main()
