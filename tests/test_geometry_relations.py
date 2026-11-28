from pathlib import Path
import unittest

import trimesh

from angrid.geometry.assets.adaptive import IndexedAsset
from angrid.geometry.queries.geometry_relations import _Node, _PartTree, query_entity_relation
from angrid.geometry.queries.surface_clearance import query_surface_clearance
from angrid.application.session import Session
from angrid.core.world import load_world, read_json
from angrid.geometry.assets.native_geometry import generate_plate_asset
from angrid.geometry.assets.voxel_assets import MAX_OCTREE_DEPTH
from tests.test_geometry_point import import_mesh


ROOT = Path(__file__).resolve().parents[1]
EMPTY = ROOT / "examples" / "m1" / "empty.json"
MODEL = ROOT / "competition" / "AI-Geometry-Models" / "GLTF" / "AI_Geometry_Input.glb"


def world_with_cubes(corner_a, corner_b):
    world = load_world(EMPTY)
    world["entities"] = [
        {"id": "a", "geometry_version": 0, "local_cell": [0, 0, 0],
         "translation_m": list(corner_a)},
        {"id": "b", "geometry_version": 0, "local_cell": [0, 0, 0],
         "translation_m": list(corner_b)},
    ]
    return world


class EntityRelationTests(unittest.TestCase):
    def test_refinement_callback_is_eligible_only_before_resolution_and_depth_limits(self):
        part_tree = object.__new__(_PartTree)
        part_tree.refinement = (object(), object())
        part_tree.tree = {"root_size_m": 1}
        part_tree.target_cell_size_m = .125
        node = _Node(bounds=None, address={"cell": {"depth": 3}}, state="boundary")

        self.assertFalse(part_tree.can_refine(node))
        part_tree.target_cell_size_m = .1
        self.assertTrue(part_tree.can_refine(node))
        node.address["cell"]["depth"] = MAX_OCTREE_DEPTH
        self.assertFalse(part_tree.can_refine(node))

    def test_exact_cube_pair_reports_separation_contact_and_intersection(self):
        cases = [
            ([0, 0, 0], [.5, 0, 0], "separated", [.25, .25]),
            ([0, 0, 0], [.25, 0, 0], "contact", [0, 0]),
            ([0, 0, 0], [.125, 0, 0], "intersect", [0, 0]),
        ]
        for corner_a, corner_b, expected_relation, expected_interval in cases:
            with self.subTest(expected_relation=expected_relation):
                session = Session(world_with_cubes(corner_a, corner_b))
                self.addCleanup(session.close)
                response = session.invoke("query_entity_relation", {
                    "entity_a_id": "a", "entity_b_id": "b",
                })
                self.assertEqual(response["status"], "ok", response)
                result = response["result"]
                self.assertEqual(result["relation"], expected_relation)
                self.assertEqual(result["distance_interval_m"], expected_interval)
                self.assertEqual(result["geometry_basis"], "stored_occupied_axis_aligned_boxes")
                self.assertEqual(result["source_volume_classification"], "exact_v1_cube")
                self.assertEqual(result["evidence"]["witness_a"]["entity_id"], "a")
                self.assertEqual(result["evidence"]["witness_b"]["entity_id"], "b")

    def test_imported_asset_parts_can_be_compared_with_a_bounded_search(self):
        session = Session(read_json(EMPTY))
        self.addCleanup(session.close)
        imported = session.invoke("import_model", {
            "source_path": str(MODEL), "voxel_size_m": .25, "part_ids": ["B001", "B002"],
        }, expected_revision=0)
        self.assertEqual(imported["status"], "ok", imported)
        asset_ref = imported["result"]["asset_ref"]
        instantiated = session.invoke("instantiate_geometry_asset", {
            "base_version": 0, "asset_ref": asset_ref, "entity_id": "assembly",
            "translation_m": [0, 0, 0],
        }, expected_revision=session.revision)
        self.assertEqual(instantiated["status"], "ok", instantiated)
        revision_before_query = session.revision
        version_before_query = session.world["version"]

        result = session.invoke("query_entity_relation", {
            "entity_a_id": "assembly", "entity_b_id": "assembly",
            "part_a_id": "B001", "part_b_id": "B002",
            "query_options": {"max_cells": 1},
        })
        self.assertEqual(result["status"], "ok", result)
        relation = result["result"]
        self.assertEqual(relation["relation"], "undetermined")
        self.assertEqual(relation["stop_reason"], "node_budget_reached")
        self.assertEqual(relation["target_resolution_m"], {"a": .25, "b": .25})
        self.assertEqual(relation["source_volume_classification"], "solid_for_closed_meshes")
        self.assertEqual(relation["preprocessing"]["budget_scope"], "box_pairs_and_child_tests")
        self.assertIn("adaptive_refinement", relation)
        self.assertEqual(relation["preprocessing"]["occupied_boxes_materialized"],
                         relation["candidate_box_counts"])
        self.assertLessEqual(relation["visited_pairs"], 1)
        self.assertEqual(relation["preprocessing"]["hierarchy_nodes_built"], 0)
        resumed = session.invoke("resume_geometry_query", {
            "continuation_ref": relation["continuation_ref"], "max_cells": 3,
        })
        self.assertEqual(resumed["status"], "ok", resumed)
        uninterrupted = session.invoke("query_entity_relation", {
            "entity_a_id": "assembly", "entity_b_id": "assembly",
            "part_a_id": "B001", "part_b_id": "B002", "query_options": {"max_cells": 4},
        })
        for key in ("relation", "visited_pairs", "remaining_pairs", "next_pair",
                    "distance_interval_m", "preprocessing", "adaptive_refinement"):
            self.assertEqual(resumed["result"][key], uninterrupted["result"][key], key)
        self.assertEqual(session.revision, revision_before_query)
        self.assertEqual(session.world["version"], version_before_query)

    def test_session_query_splits_boundary_cells_loaded_from_the_index(self):
        session = Session(read_json(EMPTY))
        self.addCleanup(session.close)
        imported = session.invoke("import_model", {
            "source_path": str(MODEL), "voxel_size_m": .0625, "part_ids": ["C040", "C011"],
        }, expected_revision=0)
        self.assertEqual(imported["status"], "ok", imported)
        placed = session.invoke("instantiate_geometry_asset", {
            "base_version": 0, "asset_ref": imported["result"]["asset_ref"],
            "entity_id": "room", "translation_m": [0, 0, 0],
        }, expected_revision=session.revision)
        self.assertEqual(placed["status"], "ok", placed)

        response = session.invoke("query_entity_relation", {
            "entity_a_id": "room", "entity_b_id": "room", "part_a_id": "C040", "part_b_id": "C011",
        })
        self.assertEqual(response["status"], "ok", response)
        self.assertGreater(response["result"]["adaptive_refinement"]["boundary_splits"], 0)
        self.assertEqual(response["result"]["relation"], "separated")

    def test_threshold_equality_and_below_threshold(self):
        session = Session(world_with_cubes([0, 0, 0], [.5, 0, 0]))
        self.addCleanup(session.close)
        for threshold, expected in ((.25, True), (.2501, False)):
            response = session.invoke("query_entity_relation", {
                "entity_a_id": "a", "entity_b_id": "b",
                "query_options": {"threshold_m": threshold, "max_cells": 1},
            })
            self.assertEqual(response["status"], "ok", response)
            self.assertIs(response["result"]["meets_threshold"], expected)

    def test_budget_after_contact_witness_keeps_possible_overlap_unresolved(self):
        world = world_with_cubes([0, 0, 0], [.25, 0, 0])
        world["format_version"] = 2
        asset_ref = "sha256:" + "1" * 64
        world["entities"][0].update(geometry_ref=asset_ref,
                                    local_bounds_m={"min": [0, 0, 0], "max": [.5, .5, .5]})
        reads = []
        nodes = {(0, 0): {"child_mask": 3}, (1, 0): {"state": "solid"}, (1, 1): {"state": "solid"}}
        def read_node(name, depth, morton):
            reads.append((name, depth, morton))
            return nodes[depth, morton]
        asset = IndexedAsset({"parts": [{"part_id": "p", "indexed_occupied_leaf_count": 2, "octree": {
            "root_size_m": .5, "max_depth": 1, "cell_size_m": .25, "origin_m": [0, 0, 0],
            "default_leaf_state": "empty"}}]}, read_node)
        def query(**options):
            return query_entity_relation(world, "a", "b", query_options=options,
                                         geometry_assets={asset_ref: asset})
        limited = query(max_cells=2)
        self.assertEqual(limited["relation"], "undetermined")
        self.assertEqual(limited["distance_interval_m"], [0, 0])
        self.assertEqual(limited["remaining_pairs"], 1)
        self.assertEqual(limited["next_pair"][0]["cell"]["morton"], 1)
        self.assertEqual(query(max_cells=3)["relation"], "intersect")
        world["entities"][1]["translation_m"][0] = 1
        reads.clear()
        separated = query(max_cells=1, threshold_m=.5)
        self.assertIs(separated["meets_threshold"], True)
        self.assertEqual(separated["distance_lower_bound_m"], .5)
        self.assertEqual(reads, [("p", 0, 0)])
        # Old indexes may not record whether a branch contains an occupied leaf.
        asset["parts"][0].pop("indexed_occupied_leaf_count")
        asset["parts"][0]["octree"]["default_leaf_state"] = "unknown"
        nodes[(1, 0)] = nodes[(1, 1)] = {"state": "unknown"}
        empty = query(max_cells=1, threshold_m=.5)
        self.assertIsNone(empty["meets_threshold"])
        self.assertEqual(empty["relation"], "undetermined")

    def test_unknown_default_includes_implicit_branch_children(self):
        world = world_with_cubes([0, 0, 0], [.25, 0, 0])
        world["format_version"] = 2
        asset_ref = "sha256:" + "2" * 64
        world["entities"][0].update(
            geometry_ref=asset_ref,
            local_bounds_m={"min": [0, 0, 0], "max": [.5, .5, .5]},
        )
        nodes = {(0, 0): {"child_mask": 1}, (1, 0): {"state": "solid"}}

        def read_node(part_id, depth, morton):
            return nodes.get((depth, morton))

        asset = IndexedAsset({"parts": [{
            "part_id": "p",
            "indexed_occupied_leaf_count": 1,
            "octree": {
                "root_size_m": .5,
                "max_depth": 1,
                "cell_size_m": .25,
                "origin_m": [0, 0, 0],
                "default_leaf_state": "unknown",
            },
        }]}, read_node)

        result = query_entity_relation(
            world, "a", "b", query_options={"max_cells": 100},
            geometry_assets={asset_ref: asset},
        )

        self.assertEqual(result["relation"], "undetermined")
        self.assertEqual(result["distance_interval_m"], [0, 0])
        self.assertEqual(result["candidate_box_counts"]["a"], 1)
        self.assertEqual(result["preprocessing"]["unknown_boxes_materialized"]["a"], 7)

    def test_explicit_unknown_leaf_is_not_skipped_as_an_empty_part(self):
        world = world_with_cubes([0, 0, 0], [0, 0, 0])
        world["format_version"] = 2
        asset_ref = "sha256:" + "3" * 64
        world["entities"][0].update(
            geometry_ref=asset_ref,
            local_bounds_m={"min": [0, 0, 0], "max": [.5, .5, .5]},
        )
        nodes = {(0, 0): {"child_mask": 1}, (1, 0): {"state": "unknown"}}
        asset = IndexedAsset({"parts": [{
            "part_id": "p",
            "indexed_occupied_leaf_count": 0,
            "indexed_unknown_leaf_count": 1,
            "octree": {
                "root_size_m": .5,
                "max_depth": 1,
                "cell_size_m": .25,
                "origin_m": [0, 0, 0],
                "default_leaf_state": "empty",
            },
        }]}, lambda _part_id, depth, morton: nodes.get((depth, morton)))

        result = query_entity_relation(
            world, "a", "b", geometry_assets={asset_ref: asset},
        )

        self.assertEqual(result["relation"], "undetermined")
        self.assertEqual(result["distance_interval_m"], [0, None])
        self.assertEqual(result["preprocessing"]["unknown_boxes_materialized"]["a"], 1)

    def test_same_target_is_rejected(self):
        session = Session(world_with_cubes([0, 0, 0], [.5, 0, 0]))
        self.addCleanup(session.close)
        response = session.invoke("query_entity_relation", {
            "entity_a_id": "a", "entity_b_id": "a",
        })
        self.assertEqual(response["status"], "failed")

    def test_adaptive_cells_use_surface_witness_without_mutating_the_asset(self):
        asset = generate_plate_asset(width_m=1, depth_m=1, thickness_m=1, voxel_size_m=1)
        world = world_with_cubes([0, 0, 0], [1.03, 0, 0])
        world["format_version"] = 2
        for entity in world["entities"]:
            entity.update(geometry_ref=asset["asset_ref"], local_bounds_m=asset["voxel_bounds_m"])
        asset_nodes_before = [dict(node) for node in asset["parts"][0]["octree"]["nodes"]]
        version_before = world["version"]

        result = query_entity_relation(
            world, "a", "b", query_options={
                "source_policy": "adaptive_cells", "epsilon_m": .01,
                "max_cells": 5000, "triangle_budget": 100000,
            }, geometry_assets={asset["asset_ref"]: asset},
        )

        self.assertEqual(result["relation"], "separated")
        self.assertEqual(result["relation_certainty"], "certified")
        self.assertAlmostEqual(result["distance_interval_m"][0], .03)
        self.assertAlmostEqual(result["distance_interval_m"][1], .03)
        self.assertLessEqual(result["distance_interval_width_m"], .01)
        self.assertEqual(result["adaptive_refinement"]["boundary_splits"], 0)
        self.assertEqual(result["adaptive_refinement"]["triangle_pairs_tested"], 144)
        self.assertEqual(world["version"], version_before)
        self.assertEqual(asset["parts"][0]["octree"]["nodes"], asset_nodes_before)

    def test_adaptive_cells_use_topology_to_resolve_zero_distance_relations(self):
        asset, source_bytes, _ = import_mesh(trimesh.creation.box(extents=[1, 1, 1]), voxel_size_m=2)
        assets = {asset["asset_ref"]: asset}
        for offset, expected in (([1, 0, 0], "contact"), ([.25, .17, .13], "intersect")):
            with self.subTest(expected=expected):
                world = world_with_cubes([0, 0, 0], offset)
                world["format_version"] = 2
                for entity in world["entities"]:
                    entity.update(geometry_ref=asset["asset_ref"], local_bounds_m=asset["voxel_bounds_m"])

                result = query_entity_relation(
                    world, "a", "b", query_options={
                        "source_policy": "adaptive_cells", "epsilon_m": 2,
                        "max_cells": 1000, "triangle_budget": 10000,
                    }, geometry_assets=assets, source_loader=lambda _ref: source_bytes,
                )

                self.assertEqual(result["relation"], expected, result)
                self.assertEqual(result["relation_certainty"], "certified")
                self.assertEqual(result["topology_fallback"]["status"], "complete")
                self.assertEqual(result["distance_interval_m"], [0, 0])

    def test_topology_fallback_continues_when_adaptive_cell_budget_is_exhausted(self):
        asset, source_bytes, _ = import_mesh(trimesh.creation.box(extents=[1, 1, 1]), voxel_size_m=2)
        world = world_with_cubes([0, 0, 0], [1, 0, 0])
        world["format_version"] = 2
        for entity in world["entities"]:
            entity.update(geometry_ref=asset["asset_ref"], local_bounds_m=asset["voxel_bounds_m"])
        resumes = []

        result = query_entity_relation(
            world, "a", "b", query_options={
                "source_policy": "adaptive_cells", "epsilon_m": 2,
                "max_cells": 1, "triangle_budget": 10000,
            }, geometry_assets={asset["asset_ref"]: asset},
            source_loader=lambda _ref: source_bytes, _suspend=resumes.append,
        )

        self.assertEqual(result["relation"], "undetermined", result)
        self.assertEqual(result["topology_fallback"]["status"], "waiting_for_budget")
        self.assertEqual(len(resumes), 1)
        resumed = resumes.pop()(1000, triangle_budget=10000)
        self.assertEqual(resumed["relation"], "contact")
        self.assertEqual(resumed["topology_fallback"]["status"], "complete")

    def test_waiting_topology_resume_caps_restarted_search_budgets(self):
        asset, source_bytes, _ = import_mesh(trimesh.creation.box(extents=[1, 1, 1]), voxel_size_m=2)
        world = world_with_cubes([0, 0, 0], [1, 0, 0])
        world["format_version"] = 2
        for entity in world["entities"]:
            entity.update(geometry_ref=asset["asset_ref"], local_bounds_m=asset["voxel_bounds_m"])
        resumes = []

        result = query_entity_relation(
            world, "a", "b", query_options={
                "source_policy": "adaptive_cells", "epsilon_m": 2,
                "max_cells": 1, "triangle_budget": 1_000_000,
            }, geometry_assets={asset["asset_ref"]: asset},
            source_loader=lambda _ref: source_bytes, _suspend=resumes.append,
        )

        self.assertEqual(result["topology_fallback"]["status"], "waiting_for_budget")
        self.assertEqual(result["topology_fallback"]["remaining_cell_budget"], 0)
        self.assertGreater(result["topology_fallback"]["remaining_triangle_budget"], 900_000)
        resumed = resumes.pop()(1000, triangle_budget=1_000_000)
        self.assertEqual(resumed["relation"], "contact")
        self.assertEqual(resumed["topology_fallback"]["status"], "complete")

    def test_topology_fallback_continues_after_its_own_budget_is_exhausted(self):
        first = trimesh.creation.box(extents=[1, 1, 1])
        second = first.copy()
        second.apply_translation([3, 0, 0])
        asset, source_bytes, _ = import_mesh(trimesh.Scene([first, second]), voxel_size_m=2)
        world = world_with_cubes([0, 0, 0], [1, 0, 0])
        world["format_version"] = 2
        for entity in world["entities"]:
            entity.update(geometry_ref=asset["asset_ref"], local_bounds_m=asset["voxel_bounds_m"])
        resumes = []

        result = query_entity_relation(
            world, "a", "b", query_options={
                "source_policy": "adaptive_cells", "epsilon_m": 2,
                "max_cells": 12, "triangle_budget": 10000,
            }, geometry_assets={asset["asset_ref"]: asset},
            source_loader=lambda _ref: source_bytes, _suspend=resumes.append,
        )

        self.assertEqual(result["relation"], "undetermined")
        self.assertEqual(result["topology_fallback"]["status"], "budget_exhausted")
        self.assertEqual(result["stop_reason"], "node_budget_reached")
        self.assertEqual(len(resumes), 1)
        resumed = resumes.pop()(1000, triangle_budget=10000)
        self.assertEqual(resumed["relation"], "contact")
        self.assertEqual(resumed["topology_fallback"]["status"], "complete")

    def test_adaptive_cells_refine_curved_geometry_and_preserve_an_unresolved_bound(self):
        asset, source_bytes, _ = import_mesh(trimesh.creation.icosphere(subdivisions=0), voxel_size_m=2)
        world = world_with_cubes([0, 0, 0], [1.3, 1.3, 1.3])
        world["format_version"] = 2
        for entity in world["entities"]:
            entity.update(geometry_ref=asset["asset_ref"], local_bounds_m=asset["voxel_bounds_m"])
        before = [dict(node) for node in asset["parts"][0]["octree"]["nodes"]]
        options = {"source_policy": "adaptive_cells", "epsilon_m": .4,
                   "max_cells": 5000, "triangle_budget": 100000}

        adaptive = query_entity_relation(
            world, "a", "b", query_options=options,
            geometry_assets={asset["asset_ref"]: asset},
            source_loader=lambda _ref: source_bytes,
        )
        source = query_surface_clearance(
            world, "a", "b", query_options={"source_policy": "source_surface",
                                               "epsilon_m": .1, "max_cells": 20000,
                                               "triangle_budget": 100000},
            geometry_assets={asset["asset_ref"]: asset}, source_loader=lambda _ref: source_bytes,
        )

        self.assertEqual(adaptive["relation"], "separated")
        self.assertGreater(adaptive["adaptive_refinement"]["boundary_splits"], 0)
        self.assertTrue(adaptive["relation_certainty"] == "certified")
        self.assertLessEqual(adaptive["distance_interval_m"][0], source["distance_interval_m"][1])
        self.assertGreaterEqual(adaptive["distance_interval_m"][1], source["distance_interval_m"][0])
        self.assertFalse(adaptive["met_tolerance"])
        self.assertEqual(asset["parts"][0]["octree"]["nodes"], before)

    def test_adaptive_cell_continuation_matches_a_single_larger_budget(self):
        asset, source_bytes, _ = import_mesh(trimesh.creation.icosphere(subdivisions=0), voxel_size_m=2)
        world = world_with_cubes([0, 0, 0], [1.3, 1.3, 1.3])
        world["format_version"] = 2
        for entity in world["entities"]:
            entity.update(geometry_ref=asset["asset_ref"], local_bounds_m=asset["voxel_bounds_m"])
        assets = {asset["asset_ref"]: asset}
        source_loader = lambda _ref: source_bytes
        resumes = []

        limited = query_entity_relation(
            world, "a", "b", query_options={
                "source_policy": "adaptive_cells", "epsilon_m": .4,
                "max_cells": 1, "triangle_budget": 1,
            }, geometry_assets=assets, source_loader=source_loader, _suspend=resumes.append,
        )
        self.assertEqual(limited["stop_reason"], "node_budget_reached")
        self.assertEqual(len(resumes), 1)
        resumed = resumes.pop()(1000, triangle_budget=10000)
        uninterrupted = query_entity_relation(
            world, "a", "b", query_options={
                "source_policy": "adaptive_cells", "epsilon_m": .4,
                "max_cells": 1001, "triangle_budget": 10001,
            }, geometry_assets=assets, source_loader=source_loader,
        )

        for key in ("relation", "distance_interval_m", "stop_reason",
                    "adaptive_refinement", "evidence"):
            self.assertEqual(resumed[key], uninterrupted[key], key)

    def test_boundary_cells_at_requested_resolution_do_not_spend_split_budget(self):
        asset, source_bytes, _ = import_mesh(trimesh.creation.icosphere(subdivisions=0), voxel_size_m=2)
        world = world_with_cubes([0, 0, 0], [1.3, 1.3, 1.3])
        world["format_version"] = 2
        for entity in world["entities"]:
            entity.update(geometry_ref=asset["asset_ref"], local_bounds_m=asset["voxel_bounds_m"])
        resumes = []

        result = query_entity_relation(
            world, "a", "b", query_options={"source_policy": "adaptive_cells", "epsilon_m": 2,
                                              "max_cells": 1, "triangle_budget": 1000},
            geometry_assets={asset["asset_ref"]: asset}, source_loader=lambda _ref: source_bytes,
            _suspend=resumes.append,
        )

        self.assertEqual(result["stop_reason"], "frontier_exhausted")
        self.assertEqual(result["adaptive_refinement"]["child_tests_charged"], 0)
        self.assertEqual(result["topology_fallback"]["status"], "waiting_for_budget")
        self.assertEqual(len(resumes), 1)

    def test_adaptive_cells_keep_open_mesh_volume_relation_undetermined(self):
        triangle = trimesh.Trimesh(
            vertices=[[0, 0, 0], [1, 0, 0], [0, 1, 0]],
            faces=[[0, 1, 2]], process=False,
        )
        asset, source_bytes, _ = import_mesh(triangle, voxel_size_m=.25)
        world = world_with_cubes([0, 0, 0], [0, 1, 0])
        world["format_version"] = 2
        for entity in world["entities"]:
            entity.update(geometry_ref=asset["asset_ref"], local_bounds_m=asset["voxel_bounds_m"])

        result = query_entity_relation(
            world, "a", "b", query_options={"source_policy": "adaptive_cells", "max_cells": 100,
                                              "triangle_budget": 1000},
            geometry_assets={asset["asset_ref"]: asset}, source_loader=lambda _ref: source_bytes,
        )

        self.assertEqual(result["relation"], "undetermined")
        self.assertEqual(result["distance_semantics"], "source_surface_distance_for_unverified_volume")
        self.assertEqual(result["adaptive_fallback"]["method"], "source_surface_distance")
        self.assertGreater(result["distance_interval_m"][0], 0)
        self.assertIsNone(result["distance_interval_m"][1])


if __name__ == "__main__":
    unittest.main()
