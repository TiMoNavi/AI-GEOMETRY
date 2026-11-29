import base64
from hashlib import sha256
from contextlib import closing
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
import trimesh

from angrid.generators.chair import PART_IDS, ChairParameters, generate_chair
from angrid.application.session import Session
from angrid.importers.gltf import MODEL_ROOT, import_glb
from angrid.geometry.assets.voxel_assets import _asset_digest
from angrid.geometry.io.glb_voxelization import voxelize_glb
from angrid.geometry.io.mesh_export import export_mesh
from angrid.geometry.assets.native_geometry import chair_to_voxel_asset, generate_plate_asset, set_plate_hole
from angrid.geometry.assets.source_mesh import load_source_part_mesh
from angrid.core.errors import WorldError
from angrid.core.world import read_json


def cube(entity_id, offset=(0, 0, 0), **fields):
    return {"id": entity_id, "geometry_version": 0, "local_cell": [0, 0, 0],
            "translation_m": list(offset), **fields}


def world(*entities):
    return {"format_version": 3, "unit": "m", "up_axis": "Z", "cell_size_m": 1,
            "version": 1, "parent_version": 0, "entities": list(entities)}


def export_asset(asset, **options):
    ref = asset["asset_ref"]
    entity = cube("one", geometry_ref=ref, local_bounds_m=asset["bounds_m"])
    return export_mesh(world(entity), {ref: asset}, **options)


def glb_scene(result):
    payload = base64.b64decode(result["content_base64"], validate=True)
    assert len(payload) == result["byte_length"]
    return trimesh.load_scene(BytesIO(payload), file_type="glb", process=False)


def adaptive_asset():
    """A side-0.5 cube and side-0.25 cube sharing one small face at x=0.5."""
    asset = {"asset_format": 2, "kind": "voxel_octree", "unit": "m", "up_axis": "Z",
             "bounds_m": {"min": [0, 0, 0], "max": [1, 1, 1]}, "voxel_size_m": .25,
             "parts": [{"part_id": "patch", "octree": {
                 "origin_m": [0, 0, 0], "cell_size_m": .25, "root_size_m": 1, "max_depth": 2,
                 "default_leaf_state": "unknown", "occupied_cells": 9, "nodes": [
                     {"depth": 0, "morton": 0, "child_mask": 3},
                     {"depth": 1, "morton": 0, "child_mask": 2},
                     {"depth": 1, "morton": 1, "state": "solid"},
                     {"depth": 2, "morton": 1, "state": "boundary"}]}}]}
    asset["asset_ref"] = _asset_digest(asset)
    return asset


class MeshExportTests(unittest.TestCase):
    def test_part_filter_can_resolve_distinct_parts_across_selected_entities(self):
        left = adaptive_asset()
        right = adaptive_asset()
        right["parts"][0]["part_id"] = "insert"
        right["asset_ref"] = _asset_digest(right)
        assets = {asset["asset_ref"]: asset for asset in (left, right)}
        entities = [cube(name, geometry_ref=asset["asset_ref"], local_bounds_m=asset["bounds_m"])
                    for name, asset in (("base", left), ("pin", right), ("copy", right))]
        assembly = world(*entities)
        output = export_mesh(assembly, assets, entity_ids=["base", "pin"], part_ids=["patch", "insert"],
                             mode="parts", surface="voxel")
        self.assertEqual(set(glb_scene(output).graph.nodes_geometry), {"patch", "insert"})
        for selected, part, error in ((["base", "pin"], "missing", "unknown part_ids"),
                                      (["pin", "copy"], "insert", "ambiguous part_id")):
            with self.subTest(part=part), self.assertRaisesRegex(WorldError, error):
                export_mesh(assembly, assets, entity_ids=selected, part_ids=[part], mode="parts")

    def test_source_packing_preserves_exact_heights_with_submetre_translation(self):
        from angrid.geometry.io.mesh_export import encode_source_mesh

        heights = np.array([1.1, 1.5, 4.15], dtype=np.float32).astype(np.float64)
        points = np.column_stack(([0, 1, 0], [0, 0, 1], heights))
        mesh = trimesh.Trimesh(vertices=points, faces=[[0, 1, 2]], process=False)
        shift = float(np.float32(.6)) - 1.5
        stored, transform, _ = encode_source_mesh(mesh, [0, 0, shift])
        np.testing.assert_array_equal(stored.vertices[:, 1] + transform[1, 3], heights + shift)

    def test_arbitrary_rotations_export_rigid_parts_and_mixed_orientation_union(self):
        from shapely import Polygon
        from scipy.spatial.transform import Rotation

        matrix = Rotation.from_euler("z", 35, degrees=True).as_matrix()
        first = cube("first")
        xf = np.array([.35, -.15, 0])
        second = cube("second", xf.tolist(), rotation_axes=matrix.tolist())
        scene = {**world(first, second), "format_version": 5}
        corners = np.array([[0., 0., 0.], [1., 0., 0.], [1., 1., 0.], [0., 1., 0.]])
        base = Polygon(corners[:, :2])
        rotated = Polygon((corners @ matrix.T + xf)[:, :2])
        for surface in ("source", "exact", "voxel"):
            result = export_mesh(scene, {}, entity_ids=["second"], surface=surface)
            mesh = glb_scene(result).to_geometry()
            points = mesh.vertices[:, [0, 2, 1]] * [1, -1, 1]
            for corner in corners @ matrix.T + xf:
                self.assertLess(np.linalg.norm(points - corner, axis=1).min(), 1e-7)
            self.assertAlmostEqual(mesh.volume, 1., places=6)
        result = export_mesh(scene, {}, surface="voxel", verify_mesh=True)
        union = glb_scene(result).to_geometry()
        self.assertTrue(union.is_watertight)
        self.assertAlmostEqual(union.volume, base.union(rotated).area, places=6)
        self.assertEqual({s["entity_id"] for s in result["meshes"][0]["triangle_sources"]}, {"first", "second"})

    def test_verification_checks_actual_glb_nodes_and_counts_reversed_duplicates(self):
        scene = trimesh.Scene()
        mesh = trimesh.creation.box()
        # Repeating one face in reverse gives each of its three edges three owners.
        mesh.faces = np.vstack((mesh.faces, mesh.faces[0, ::-1]))
        scene.add_geometry(mesh, node_name="duplicate", geom_name="duplicate")
        scene.add_geometry(trimesh.creation.box(), node_name="intact", geom_name="intact")
        blob = scene.export(file_type="glb")
        asset = voxelize_glb(blob, .25)
        output = export_asset(asset, mode="parts", surface="source", source_loader=lambda _: blob,
                              verify_mesh=True)
        report = output["mesh_verification"]
        self.assertEqual(report["sha256"], sha256(base64.b64decode(output["content_base64"])).hexdigest())
        duplicate, intact = report["meshes"]
        self.assertEqual((duplicate["node"], duplicate["duplicate_face_count"], duplicate["nonmanifold_edge_count"]),
                         ("duplicate", 1, 3))
        self.assertFalse(duplicate["watertight"])
        self.assertTrue(intact["watertight"])
        self.assertEqual(intact["boundary_edge_count"], 0)

    def test_source_export_only_loads_selected_asset_headers_and_decodes_each_glb_once(self):
        path = Path(__file__).resolve().parents[1] / "examples/m1/empty.json"
        with closing(Session(read_json(path))) as session:
            def run(tool, **args):
                result = session.invoke(tool, args, expected_revision=session.revision)
                self.assertEqual(result["status"], "ok", result.get("error"))
                return result["result"]

            ref = run("import_model", source_path="GLTF/AI_Geometry_Input.glb",
                      part_ids=["A002", "B002"], voxel_size_m=.5)["asset_ref"]
            other = run("geometry-create-plate")["asset_ref"]
            for name, key in (("child", ref), ("other", other)):
                run("instantiate_geometry_asset", base_version=session.world["version"],
                    asset_ref=key, entity_id=name, translation_m=[0, 0, 0])
            run("geometry-create-assembly", base_version=session.world["version"], entity_id="holder")
            run("geometry-reparent-entity", base_version=session.world["version"], entity_id="child",
                parent_id="holder")
            with (patch.object(session._store, "get_asset", side_effect=AssertionError("full manifest")),
                  patch.object(session._store, "_cached_node", side_effect=AssertionError("octree node")),
                  patch.object(session._store, "indexed_asset", wraps=session._store.indexed_asset) as header,
                  patch("trimesh.load_scene", wraps=trimesh.load_scene) as decoder):
                result = run("model-export-geometry", entity_ids=["holder"], mode="parts", surface="source")
            self.assertEqual(header.call_count, 1)
            self.assertEqual(header.call_args.args[0], ref)
            self.assertEqual(decoder.call_count, 1)
            self.assertEqual(result["search_method"], "direct")
            self.assertEqual(result["triangle_count"], 72)
            self.assertEqual(set(glb_scene(result).geometry), {"A002", "B002"})

            mixed = run("model-export-geometry", mode="parts", surface="auto")
            self.assertEqual(mixed["search_method"], "mixed")
            occupied = run("model-export-geometry", entity_ids=["holder"], mode="parts", surface="auto")
            self.assertEqual(occupied["search_method"], "octree")

    def test_rotated_native_plate_exports_in_world_axes_for_every_surface(self):
        asset = generate_plate_asset(width_m=1, depth_m=.5, thickness_m=.25, voxel_size_m=.25)
        ref = asset["asset_ref"]
        parent = cube("group", (4, 6, 8), kind="assembly", rotation_axes=[3, 2, -1])
        member = cube("plate", (1, 0, 0), parent_id="group", geometry_ref=ref,
                      local_bounds_m=asset["voxel_bounds_m"])
        scene = {**world(parent, member), "format_version": 4}
        for surface in ("exact", "voxel", "source"):
            with self.subTest(surface=surface):
                output = export_mesh(scene, {ref: asset}, entity_ids=["group"], surface=surface)
                # The group's +Y quarter-turn sends the child's long axis to world -Z.
                # glTF then expresses these bounds in its Y-up frame.
                np.testing.assert_array_equal(glb_scene(output).bounds, [[4, 6, -6.5], [4.25, 7, -6]])

    def test_repeated_source_instances_share_decoding_and_keep_independent_rotations(self):
        original = trimesh.Scene()
        original.add_geometry(trimesh.creation.box(extents=[1., .5, .25]), node_name="one")
        blob = original.export(file_type="glb")
        asset = voxelize_glb(blob, .25)
        ref = asset["asset_ref"]
        instances = [cube(name, geometry_ref=ref, local_bounds_m=asset["bounds_m"], rotation_axes=axes)
                     for name, axes in (("rotated", [-2, 1, 3]), ("plain", [1, 2, 3]))]
        scene = {**world(*instances), "format_version": 4}
        kwargs = {"surface": "source", "mode": "parts", "source_loader": lambda _: blob}
        together = export_mesh(scene, {ref: asset}, **kwargs)
        parsed = glb_scene(together)
        for item in together["meshes"]:
            name = item["triangle_sources"][0]["entity_id"]
            standalone = glb_scene(export_mesh(scene, {ref: asset}, entity_ids=[name], **kwargs))
            transform, key = parsed.graph[item["name"]]
            mesh = parsed.geometry[key].copy()
            mesh.apply_transform(transform)
            np.testing.assert_array_equal(mesh.bounds, standalone.bounds)

    def test_indexed_glb_preserves_order_and_rotated_world_poses_without_source(self):
        from experiments.contest.contest_door_clearance import call

        path = Path(__file__).resolve().parents[1] / "examples/m1/empty.json"
        with closing(Session(read_json(path))) as session:
            imported = call(session, "import_model", source_path="GLTF/AI_Geometry_Input.glb",
                            part_ids=["C011", "C012"], voxel_size_m=.1)
            for entity, x in (("one", 1.), ("two", 3.)):
                call(session, "instantiate_geometry_asset", base_version=session.world["version"],
                     asset_ref=imported["asset_ref"], entity_id=entity, translation_m=[x, 2, 3])
            call(session, "geometry-rotate", base_version=session.world["version"], ids=["two"],
                 pivot_m=[1, 2, 0], axis="z", angle_deg=23)
            expected = glb_scene(call(session, "model-export-geometry", mode="parts", surface="source"))
            with patch.object(session._store, "surface_bytes", side_effect=AssertionError("unexpected source read")):
                output = call(session, "model-export-geometry", mode="parts", surface="indexed", verify_mesh=True)
                emitted = glb_scene(output)
                self.assertEqual(output["search_method"], "indexed_faces")
                self.assertEqual(output["geometry_reads"]["source_scene_decodes"], 0)
                self.assertEqual(output["geometry_reads"]["indexed_surface_face_reads"] * 2, output["triangle_count"])
                self.assertEqual(set(emitted.graph.nodes_geometry), set(expected.graph.nodes_geometry))
                for name in expected.graph.nodes_geometry:
                    transform, key = emitted.graph[name]
                    wanted, reference = expected.graph[name]
                    np.testing.assert_allclose(emitted.geometry[key].triangles + transform[:3, 3],
                                               expected.geometry[reference].triangles + wanted[:3, 3],
                                               rtol=0, atol=2e-7)
                with patch.object(session._store, "indexed_surface_faces", side_effect=AssertionError("over budget")):
                    limited = session.invoke("model-export-geometry", {"mode": "parts", "surface": "indexed",
                                                                     "max_triangles": output["triangle_count"] - 1})
                self.assertEqual(limited["status"], "failed")
                self.assertIn("max_triangles", limited["error"])

        with self.assertRaisesRegex(WorldError, "surface face index"):
            export_mesh(world(cube("unindexed")), {}, surface="indexed")

    def test_indexed_parts_keep_coincident_support_planes_after_float32_encoding(self):
        from angrid.geometry.assets.adaptive import IndexedAsset

        support_z = float(np.float32(.6))
        assets, entities = {}, []
        for name, bottom, top, shift in (("base", 0., support_z, 0.), ("upper", 1.5, 4.15, support_z-1.5)):
            mesh = trimesh.creation.box(bounds=[[0, 0, bottom], [1, 1, top]])
            ref = "sha256:" + sha256(name.encode()).hexdigest()
            assets[ref] = IndexedAsset({"asset_ref": ref, "source": {"format": "angrid_native"},
                                        "parts": [{"part_id": name, "triangle_count": len(mesh.faces)}]},
                                       None, lambda part, ids, mesh=mesh: mesh.triangles)
            entities.append(cube(name, [0, 0, shift], geometry_ref=ref,
                                 local_bounds_m={"min": [0, 0, bottom], "max": [1, 1, top]}))
        emitted = glb_scene(export_mesh(world(*entities), assets, mode="parts", surface="indexed"))
        heights = {}
        for name in emitted.graph.nodes_geometry:
            transform, key = emitted.graph[name]
            heights[name] = emitted.geometry[key].vertices[:, 1] + transform[1, 3]
        self.assertEqual(heights["base"].max(), heights["upper"].min())

    def test_translated_source_frame_preserves_sub_float32_clearances(self):
        from angrid.geometry.assets.adaptive import IndexedAsset

        offset = float(np.float32(.12))
        source_frame = np.eye(4)
        source_frame[2, 3] = offset
        base = trimesh.creation.box(bounds=[[0, 0, 0], [2, 2, float(np.float32(.6))]])
        stem = trimesh.creation.box(bounds=[[0, 0, float(np.float32(1.1))], [.1, .1, 1.5]])
        body = trimesh.creation.box(bounds=[[-1, -1, 1.5], [1, 1, 5.5]])
        assets, entities = {}, []
        for name, mesh in (("base", base), ("upper", trimesh.util.concatenate([stem, body]))):
            mesh.apply_translation([0, 0, offset])
            ref = "sha256:" + sha256(name.encode()).hexdigest()
            asset = {"asset_ref": ref, "source": {"format": "glb", "sha256": name,
                     "source_to_asset": source_frame.ravel().tolist()},
                     "parts": [{"part_id": name, "triangle_count": len(mesh.faces)}]}
            assets[ref] = IndexedAsset(asset, None, lambda part, ids, mesh=mesh: mesh.triangles)
            entities.append(cube(name, geometry_ref=ref,
                                 local_bounds_m={"min": mesh.bounds[0].tolist(), "max": mesh.bounds[1].tolist()}))

        contact_shift = float(np.float32(.6)) - 1.5
        for delta in (-2.0**-26, 0., 2.0**-26):
            entities[1]["translation_m"][2] = contact_shift + delta
            for same_file in (False, True):
                heights = {}
                for group in ([entities] if same_file else [[entity] for entity in entities]):
                    scene = glb_scene(export_mesh(world(*group), assets, mode="parts", surface="indexed"))
                    for name in scene.graph.nodes_geometry:
                        pose, geometry = scene.graph[name]
                        heights[name] = np.unique(scene.geometry[geometry].vertices[:, 1] + pose[1, 3])
                with self.subTest(delta=delta, same_file=same_file):
                    self.assertEqual(heights["upper"][1] - heights["base"][-1], delta)

    def test_unions_remove_contacts_and_overlaps_and_retain_triangle_sources(self):
        scene = world(cube("A"), cube("B", (1, 0, 0)))
        union = export_mesh(scene, {})
        self.assertEqual(union["triangle_count"], 20)
        geometry = glb_scene(union).geometry["assembly"]
        self.assertTrue(geometry.is_watertight)
        self.assertAlmostEqual(geometry.volume, 2)
        spans = geometry.metadata["angrid"]["triangle_sources"]
        self.assertEqual([(s["entity_id"], s["first_triangle"], s["triangle_count"]) for s in spans],
                         [("A", 0, 10), ("B", 10, 10)])
        parts = export_mesh(scene, {}, mode="parts")
        self.assertEqual(parts["triangle_count"], 24)
        self.assertEqual(len(glb_scene(parts).geometry), 2)
        scene["entities"][1]["translation_m"][0] = .5
        self.assertAlmostEqual(glb_scene(export_mesh(scene, {})).to_geometry().volume, 1.5)

    def test_world_snapshot_resolves_assembly_positions_and_selection_once(self):
        scene = world(cube("group", (2, -3, 4), kind="assembly"),
                      cube("member", (0, 2, 0), parent_id="group", local_cell=[1, 0, 0]),
                      cube("other", (10, 0, 0)))
        result = export_mesh(scene, {}, entity_ids=["group", "member"])
        self.assertEqual([source["entity_id"] for source in result["sources"]], ["member"])
        # glTF world (x,z,-y) of the unit AnGrid cube at (3,-1,4).
        np.testing.assert_allclose(glb_scene(result).bounds, [[3, 4, 0], [4, 5, 1]])

    def test_coarse_fine_neighbors_share_edges_and_report_voxel_semantics(self):
        asset = adaptive_asset()
        result = export_asset(asset)
        mesh = glb_scene(result).to_geometry()
        self.assertTrue(mesh.is_watertight)
        self.assertTrue(mesh.is_winding_consistent)
        self.assertEqual(mesh.euler_number, 2)
        self.assertAlmostEqual(mesh.volume, .5**3 + .25**3)
        self.assertAlmostEqual(mesh.area, 6 * (.5**2 + .25**2) - 2 * .25**2)
        self.assertEqual(result["sources"][0]["default_leaf_state"], "unknown")
        self.assertEqual(result["sources"][0]["unknown_policy"], "omit_unknown")
        self.assertEqual(result["sources"][0]["geometry_basis"], "occupied_octree")
        with self.assertRaisesRegex(WorldError, "exact"):
            export_asset(asset, surface="exact")

    def test_native_chair_surfaces_roundtrip_and_parts_retain_stable_ids(self):
        for pitch, face_count in ((.025, 3312), (.0125, 13248)):
            with self.subTest(pitch=pitch):
                chair = chair_to_voxel_asset(generate_chair(ChairParameters(voxel_size_m=pitch)))
                for surface in ("voxel", "exact"):
                    result = export_asset(chair, surface=surface)
                    mesh = glb_scene(result).to_geometry()
                    self.assertTrue(mesh.is_watertight)
                    self.assertTrue(mesh.is_winding_consistent)
                    self.assertAlmostEqual(mesh.volume, .019, places=8)
                    np.testing.assert_allclose(mesh.extents, [.4, .8, .4], atol=1e-7)
                    if surface == "voxel":
                        self.assertEqual(result["triangle_count"], face_count)
                parts = glb_scene(export_asset(chair, mode="parts", surface="exact"))
                self.assertEqual(set(parts.geometry), set(PART_IDS))
                self.assertEqual({item.metadata["angrid"]["triangle_sources"][0]["part_id"]
                                  for item in parts.geometry.values()}, set(PART_IDS))
                seat = export_asset(chair, mode="parts", part_ids=["seat"])
                self.assertEqual(glb_scene(seat).to_geometry().volume, parts.geometry["seat"].volume)

    def test_reimport_resolves_original_chair_part_ids(self):
        chair = chair_to_voxel_asset(generate_chair())
        output = export_asset(chair, mode="parts")
        with TemporaryDirectory(dir=MODEL_ROOT) as directory:
            path = Path(directory) / "generated.glb"
            path.write_bytes(base64.b64decode(output["content_base64"]))
            imported, _ = import_glb(str(path), voxel_size_m=.025)
        self.assertEqual({part["part_id"] for part in imported["parts"]}, set(PART_IDS))
        np.testing.assert_allclose(imported["bounds_m"]["max"], [.4, .4, .8], atol=1e-7)

    def test_exact_subvoxel_hole_survives_glb_output(self):
        plain = generate_plate_asset()
        width = .002
        cut = set_plate_hole(plain, width_m=width)
        prior = glb_scene(export_asset(plain)).to_geometry()
        edited = glb_scene(export_asset(cut)).to_geometry()
        self.assertEqual(prior.euler_number, 2)
        self.assertEqual(edited.euler_number, 0)
        self.assertTrue(edited.is_watertight)
        self.assertTrue(edited.is_winding_consistent)
        self.assertAlmostEqual(prior.volume - edited.volume, width**2 * .015625, places=11)
        occupied = glb_scene(export_asset(cut, surface="voxel")).to_geometry()
        self.assertGreater(occupied.volume, edited.volume)

    def test_source_parts_preserve_faces_placement_and_open_surface_evidence(self):
        scene = trimesh.Scene()
        scene.add_geometry(trimesh.creation.icosphere(subdivisions=1, radius=.5),
                           geom_name="sphere", node_name="sphere")
        patch = trimesh.Trimesh(vertices=[[.9, .1, .1], [1.1, .2, .1], [1.1, .3, .4]],
                                faces=[[0, 1, 2]], process=False)
        scene.add_geometry(patch, geom_name="patch", node_name="patch")
        blob = scene.export(file_type="glb")
        asset = voxelize_glb(blob, .25)
        ref = asset["asset_ref"]
        parent = cube("group", (15, -1, 7), kind="assembly")
        child = cube("child", (2, 3, 2), parent_id="group", geometry_ref=ref,
                     local_bounds_m=asset["bounds_m"])
        reads = []

        def source_loader(key):
            reads.append(key)
            return blob

        result = export_mesh(world(parent, child), {ref: asset}, entity_ids=["group"],
                             surface="source", mode="parts", source_loader=source_loader)
        self.assertEqual(reads, [ref])
        self.assertEqual(result["triangle_count"], 81)
        parsed = glb_scene(result)
        for part in asset["parts"]:
            name = part["part_id"]
            transform, key = parsed.graph[name]
            emitted = parsed.geometry[key].copy()
            emitted.apply_transform(transform)
            actual = emitted.triangles[:, :, [0, 2, 1]] * [1, -1, 1]
            original = load_source_part_mesh(blob, asset, part)
            expected = original.triangles + [17, 2, 9]
            span, = emitted.metadata["angrid"]["triangle_sources"]
            observed = np.linalg.norm(actual - expected, axis=2).max()
            self.assertAlmostEqual(observed, span["max_vertex_encoding_error_m"], places=12)
            self.assertLess(observed, 1e-7)
            self.assertEqual((span["first_triangle"], span["first_source_face"], span["triangle_count"]),
                             (0, 0, part["triangle_count"]))
            self.assertEqual(span["source_blob_ref"], asset["source_blob_ref"])
            self.assertEqual(span["encoded_index_watertight"], name == "sphere")
            self.assertEqual(span["source_volume_classification"],
                             "solid_for_closed_meshes" if name == "sphere" else "unknown_if_open_mesh")
        with self.assertRaisesRegex(WorldError, "mode='parts'"):
            export_asset(asset, surface="source", source_loader=source_loader)
        for loader, reason in ((None, "source bytes"), (lambda ref: b"tampered", "do not match")):
            with self.subTest(reason=reason), self.assertRaisesRegex(WorldError, reason):
                export_asset(asset, part_ids=["sphere"], surface="source", source_loader=loader)
        with self.assertRaisesRegex(WorldError, "max_triangles"):
            export_asset(asset, part_ids=["sphere"], surface="source", source_loader=source_loader,
                         max_triangles=79)

    def test_source_native_cutout_and_standalone_cube(self):
        plate = set_plate_hole(generate_plate_asset(), width_m=.002)
        result = export_asset(plate, surface="source")
        mesh = glb_scene(result).to_geometry()
        self.assertEqual(result["triangle_count"], 32)
        self.assertEqual(mesh.euler_number, 0)
        self.assertTrue(mesh.is_watertight)
        self.assertTrue(mesh.is_winding_consistent)
        self.assertAlmostEqual(mesh.volume, (.125 ** 2 - .002 ** 2) * .015625, places=11)
        solitary = world(cube("tiny shift", (2e-9, 3e-9, 4e-9), local_cell=[3, 2, 1]))
        result = export_mesh(solitary, {}, surface="source")
        np.testing.assert_allclose(glb_scene(result).bounds[0],
                                   [3 + 2e-9, 1 + 4e-9, -(3 + 3e-9)], rtol=0, atol=1e-14)

    def test_limits_reject_partial_or_ambiguous_results(self):
        scene = world(cube("a"), cube("b", (1, 0, 0)))
        for options, reason in (({"max_triangles": 19}, "max_triangles"),
                                ({"max_cells": 1}, "max_cells"),
                                ({"part_ids": ["a"]}, "part_ids"),
                                ({"entity_ids": ["bad"]}, "entity ID"),
                                ({"entity_ids": []}, "no occupied surface")):
            with self.subTest(options=options), self.assertRaisesRegex(WorldError, reason):
                export_mesh(scene, {}, **options)
