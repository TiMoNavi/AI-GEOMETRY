from pathlib import Path
import unittest

from angrid.adaptive import IndexedAsset
from angrid.geometry_relations import query_entity_relation
from angrid.history import Session
from angrid.world import load_world, read_json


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
        self.assertEqual(relation["preprocessing"]["budget_scope"], "visited_box_pairs_only")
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
                    "distance_interval_m", "preprocessing"):
            self.assertEqual(resumed["result"][key], uninterrupted["result"][key], key)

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
        self.assertEqual(empty["relation"], "empty")

    def test_same_target_is_rejected(self):
        session = Session(world_with_cubes([0, 0, 0], [.5, 0, 0]))
        self.addCleanup(session.close)
        response = session.invoke("query_entity_relation", {
            "entity_a_id": "a", "entity_b_id": "a",
        })
        self.assertEqual(response["status"], "failed")


if __name__ == "__main__":
    unittest.main()
