from fractions import Fraction
import unittest

import trimesh

from angrid.geometry.motion.translation_sweep import _triangle_time, query_translation_sweep
from tests.test_geometry_point import import_mesh
from tests.test_geometry_relations import world_with_cubes


def cubes(a, b, displacement, **options):
    return query_translation_sweep(world_with_cubes(a, b), "a", "b", displacement, **options)


class TranslationSweepTests(unittest.TestCase):
    def test_workbench_uses_whole_part_bounds_or_surface_contact_on_the_requested_path(self):
        from contextlib import closing
        from angrid.application.documents import EMPTY_WORLD
        from angrid.application.session import Session
        from angrid.core.world import read_json

        with closing(Session(read_json(EMPTY_WORLD))) as session:
            def call(tool, **args):
                reply = session.invoke(tool, args, expected_revision=session.revision)
                self.assertEqual(reply["status"], "ok", reply.get("error"))
                return reply["result"]

            asset = call("geometry-create-plate", width_m=1, depth_m=1, thickness_m=1, voxel_size_m=.125)
            for entity, z in (("moving", 2), ("fixed", 0)):
                call("instantiate_geometry_asset", entity_id=entity, asset_ref=asset["asset_ref"],
                     translation_m=[0, 0, z], base_version=session.world["version"])
            query = dict(moving_entity_id="moving", fixed_entity_id="fixed", surface_policy="indexed_only")
            tool = "motion-check-translation"
            separated = call(tool, **query, displacement_m=[2, 0, 0])
            self.assertEqual(separated["stop_reason"], "disjoint_swept_occupied_envelopes")
            self.assertEqual(separated["geometry_reads"]["indexed_surface_face_reads"], 0)
            self.assertEqual(separated["triangle_pairs_tested"], 0)
            self.assertTrue(separated["complete"])
            self.assertIs(separated["end_support_contact"], False)
            seated = call(tool, **query, start_offset_m=[0, 0, -.5], displacement_m=[0, 0, -.5])
            self.assertEqual(seated["first_boundary_contact_t_exact"], "1")
            self.assertIs(seated["end_support_contact"], True)
            self.assertIs(seated["penetration"], False)
            crossing = call(tool, **query, displacement_m=[0, 0, -4])
            self.assertIs(crossing["penetration"], True)
            self.assertEqual(crossing["first_boundary_contact_t_exact"], "1/4")
            target = crossing["first_contact_target"]
            self.assertEqual(target["displacement_exact_m"], ["0", "0", "-1"])
            self.assertEqual(target["translate_args"]["delta"], target["displacement_m"])
            prefix = call(tool, **query, displacement_m=target["displacement_m"])
            self.assertIs(prefix["penetration"], False)
            self.assertIs(prefix["end_support_contact"], True)
            call("translate", **prefix["first_contact_target"]["translate_args"])
            stored = call(tool, **query, start_offset_m=[0, 0, 1], displacement_m=[0, 0, -1])
            self.assertIs(stored["end_support_contact"], True)
            self.assertIs(stored["penetration"], False)
            self.assertIsNone(stored["first_contact_target"]["translate_args"])
            # Discard only the test document's optional coordinate index. The
            # octree and occupied envelope remain available to the same query.
            session._store.db.execute("DELETE FROM surface_face_sets")
            missing = call(tool, **query, displacement_m=[0, 0, -1])
            self.assertFalse(missing["complete"])
            self.assertIsNone(missing["penetration"])
            self.assertIsNone(missing["end_support_contact"])
            self.assertEqual(missing["next_action"], "model-prepare-surface-index")

    def test_indexed_translation_reads_face_rows_without_calling_source_loader(self):
        from angrid.geometry.assets.adaptive import IndexedAsset
        from angrid.geometry.assets.source_mesh import load_source_part_mesh

        asset, blob, _ = import_mesh(trimesh.creation.box(extents=[1, 1, 1]), voxel_size_m=.5)
        part = asset["parts"][0]
        nodes = {(n["depth"], n["morton"]): n for n in part["octree"]["nodes"]}
        part["indexed_surface_face_count"] = part["triangle_count"]
        triangles = load_source_part_mesh(blob, asset, part).triangles
        del part["bounds_m"]  # strict broad phase can only see the occupied-cell cover
        reads = []

        def read_faces(name, ids):
            reads.extend(ids)
            return triangles[ids]

        indexed = IndexedAsset(asset, lambda name, depth, morton: nodes.get((depth, morton)), read_faces)
        world = world_with_cubes([0, 0, 2], [0, 0, 0])
        world["format_version"] = 2
        for entity in world["entities"]:
            entity.update(geometry_ref=asset["asset_ref"], local_bounds_m=asset["voxel_bounds_m"])
        result = query_translation_sweep(world, "a", "b", [0, 0, -1], geometry_assets={asset["asset_ref"]: indexed},
                                         surface_policy="indexed_only", source_loader=lambda _: self.fail("source read"))
        self.assertTrue(reads)
        self.assertIs(result["penetration"], False)
        self.assertIs(result["end_support_contact"], True)
        self.assertEqual(result["first_boundary_contact_t_exact"], "1")

        # The same boundary lying inside another solid cannot be declared clear
        # just because no triangles have crossed during a short translation.
        small = world_with_cubes([.5] * 3, [0, 0, 0])
        small["format_version"] = 2
        large_asset, large_blob, _ = import_mesh(trimesh.creation.box(extents=[2, 2, 2]), voxel_size_m=.5)
        large_part = large_asset["parts"][0]
        large_mesh = load_source_part_mesh(large_blob, large_asset, large_part)
        large_nodes = {(n["depth"], n["morton"]): n for n in large_part["octree"]["nodes"]}
        large_part["indexed_surface_face_count"] = large_part["triangle_count"]
        fixed = IndexedAsset(large_asset, lambda name, depth, morton: large_nodes.get((depth, morton)),
                             lambda name, ids: large_mesh.triangles[ids])
        small["entities"][1].update(geometry_ref=fixed["asset_ref"], local_bounds_m=fixed["voxel_bounds_m"])
        contained = query_translation_sweep(small, "a", "b", [.1, 0, 0], geometry_assets={fixed["asset_ref"]: fixed},
                                            surface_policy="indexed_only")
        self.assertIsNone(contained["penetration"])
        self.assertEqual(contained["stop_reason"], "initial_interiors_undetermined")

    def test_selected_parts_start_apart_with_overlapping_multi_part_asset_bounds(self):
        from contextlib import closing
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from angrid.application.documents import EMPTY_WORLD
        from angrid.application.session import Session
        from angrid.core.world import read_json
        from tests.test_geometry_point import MODEL_ROOT

        scene = trimesh.Scene()
        unit_box = trimesh.creation.box()
        scene.add_geometry(unit_box, node_name="fixture")
        # A second component makes the shared asset bounds taller than four metres.
        scene.add_geometry(unit_box.copy(), node_name="upper",
                           transform=trimesh.transformations.translation_matrix([0, 4, 0]))
        with TemporaryDirectory(dir=MODEL_ROOT) as directory, closing(Session(read_json(EMPTY_WORLD))) as session:
            path = Path(directory) / "two-parts.glb"
            scene.export(path)
            def call(tool, **args):
                reply = session.invoke(tool, args, expected_revision=session.revision)
                self.assertEqual(reply["status"], "ok", reply.get("error"))
                return reply["result"]

            ref = call("import_model", source_path=str(path), voxel_size_m=.125)["asset_ref"]
            for entity, z in (("moving", 2), ("fixed", 0)):
                call("instantiate_geometry_asset", entity_id=entity, asset_ref=ref,
                     translation_m=[0, 0, z], base_version=session.world["version"])
            selected = session._store.get_asset(ref)["parts"][0]["part_id"]
            receipt = call("motion-check-translation", moving_entity_id="moving", fixed_entity_id="fixed",
                           moving_part_id=selected, fixed_part_id=selected, displacement_m=[0, 0, -1],
                           surface_policy="indexed_only")
            self.assertIs(receipt["penetration"], False)
            self.assertIs(receipt["end_support_contact"], True)
            self.assertEqual(receipt["first_boundary_contact_t_exact"], "1")

    def test_non_quarter_turn_instance_keeps_continuous_end_contact(self):
        from angrid.geometry.editing.operations import rotate

        mesh = trimesh.creation.box(extents=[1, 1, 1])
        asset, blob, _ = import_mesh(mesh, voxel_size_m=.5)
        world = world_with_cubes([0, 0, 2], [0, 0, 0])
        world["format_version"] = 2
        for entity in world["entities"]:
            entity.update(geometry_ref=asset["asset_ref"], local_bounds_m=asset["voxel_bounds_m"])
        world = rotate(world, world["version"], ["a"], [0, 0, 0], "z", 35)
        result = query_translation_sweep(world, "a", "b", [0, 0, -1],
                                         geometry_assets={asset["asset_ref"]: asset}, source_loader=lambda _: blob)
        self.assertEqual(result["first_boundary_contact_t_exact"], "1")
        self.assertIs(result["penetration"], False)
        self.assertIs(result["end_support_contact"], True)

    def test_terminal_area_contact_and_positive_gap(self):
        result = cubes([0, 0, .25], [0, 0, 0], [0, 0, -1], start_offset_m=[0, 0, 1])
        self.assertEqual(result["first_boundary_contact_t_exact"], "1")
        self.assertIs(result["penetration"], False)
        self.assertIs(result["end_support_contact"], True)
        self.assertGreaterEqual(len(result["support_witness"]["polygon_m"]), 3)
        gap = cubes([0, 0, .5], [0, 0, 0], [0, 0, -.125])
        self.assertEqual((gap["penetration"], gap["end_support_contact"]), (False, False))

    def test_disjoint_endpoints_can_hide_intermediate_penetration(self):
        result = cubes([0, 0, 1], [0, 0, 0], [0, 0, -2])
        self.assertEqual(result["first_boundary_contact_t_exact"], "3/8")
        self.assertIs(result["penetration"], True)
        self.assertIs(result["end_support_contact"], False)
        self.assertIsNotNone(result["penetration_witness"])

    def test_contact_displacement_cannot_be_rounded_into_a_commit(self):
        # At the first contact on this oblique path the lateral displacement is 1/12 m.
        result = cubes([0, 0, 1], [0, 0, 0], [.25, 0, -2.25])
        target = result["first_contact_target"]
        self.assertEqual(target["displacement_exact_m"], ["1/12", "0", "-3/4"])
        self.assertIsNone(target["displacement_m"])
        self.assertIsNone(target["translate_args"])
        # Even an exactly representable displacement can be rounded away when
        # added to the stored entity translation at a large world coordinate.
        result = cubes([0, 0, 1e16 + 2], [0, 0, 1e16], [0, 0, -3])
        target = result["first_contact_target"]
        self.assertEqual(target["displacement_m"], [0., 0., -1.75])
        self.assertEqual(target["status"], "target_pose_not_representable")
        self.assertIsNone(target["translate_args"])

    def test_contained_start_without_boundary_crossing_stays_undetermined(self):
        asset, blob, _ = import_mesh(trimesh.creation.box(extents=[2, 2, 2]), voxel_size_m=1)
        world = world_with_cubes([.5] * 3, [0] * 3)
        world["format_version"] = 2
        world["entities"][1].update(geometry_ref=asset["asset_ref"], local_bounds_m=asset["voxel_bounds_m"])
        result = query_translation_sweep(world, "a", "b", [0, 0, .125],
                                         geometry_assets={asset["asset_ref"]: asset}, source_loader=lambda _: blob)
        self.assertIsNone(result["first_boundary_witness"])
        self.assertIsNone(result["penetration"])
        self.assertEqual(result["stop_reason"], "initial_interiors_undetermined")

    def test_partial_coverage_and_point_contact_cannot_certify_support(self):
        partial = cubes([0, 0, 1], [0, 0, 0], [0, 0, -2], triangle_budget=1)
        self.assertEqual(partial["stop_reason"], "triangle_budget_reached")
        self.assertIsNone(partial["end_support_contact"])
        self.assertIsNotNone(partial["next_pair"])
        corner = cubes([.5] * 3, [0, 0, 0], [-.25] * 3)
        self.assertEqual((corner["first_boundary_contact_t"], corner["end_support_contact"]), (1, False))

    def test_open_source_can_certify_boundary_contact_but_not_solid_support(self):
        # GLB is Y-up; this face is horizontal in the reconstructed Z-up world.
        triangle = trimesh.Trimesh(vertices=[[0, 0, 0], [.5, 0, 0], [0, 0, .5]], faces=[[0, 1, 2]])
        asset, blob, _ = import_mesh(triangle, voxel_size_m=.25)
        world = world_with_cubes([0, 0, 1], [0, 0, 0])
        world["format_version"] = 2
        for entity in world["entities"]:
            entity.update(geometry_ref=asset["asset_ref"], local_bounds_m=asset["voxel_bounds_m"])
        result = query_translation_sweep(world, "a", "b", [0, 0, -1],
                                         geometry_assets={asset["asset_ref"]: asset}, source_loader=lambda _: blob)
        self.assertEqual(result["first_boundary_contact_t_exact"], "1")
        self.assertIsNotNone(result["end_area_witness"])
        self.assertIsNone(result["penetration"])
        self.assertIsNone(result["end_support_contact"])

    def test_coplanar_triangles_and_degenerate_segments(self):
        def tri(points):
            return tuple(tuple(map(Fraction, p)) for p in points)
        a = tri([(0, 0, 0), (2, 0, 0), (0, 2, 0)])
        b = tri([(2, 2, 0), (5, 2, 0), (2, 5, 0)])
        self.assertIsNone(_triangle_time(a, b, tri([(1, 0, 0)])[0]))
        b = tri([(3, 3, 3)] * 3)
        a = tri([(0, 0, 0), (1, 1, 1), (2, 2, 2)])
        self.assertEqual(_triangle_time(a, b, tri([(2, 2, 2)])[0]), (Fraction(1, 2), 1))
