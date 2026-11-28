from unittest import TestCase

from angrid.core.errors import WorldError
from angrid.geometry.queries.cell_connectivity import connected_cell_regions
from angrid.geometry.queries.cell_selection import walk_selection


def morton(x, y, z, depth):
    key = 0
    for shift in reversed(range(depth)):
        octant = ((x >> shift) & 1) | (((y >> shift) & 1) << 1) | (((z >> shift) & 1) << 2)
        key = (key << 3) | octant
    return key


def cell(depth, x, y, z, state):
    return {"depth": depth, "morton": morton(x, y, z, depth), "state": state}


def walk(cells, frontier=()):
    return {"cells": cells, "frontier": list(frontier), "complete": not frontier}


class CellConnectivityTests(TestCase):
    def test_mixed_depth_face_contacts_include_all_finer_neighbors(self):
        # Four separate finer islands on the x=4 plane contact the big cube.
        big = cell(1, 0, 0, 0, "solid")
        fine = [cell(3, 4, y, z, "solid") for y in (0, 3) for z in (0, 3)]
        # Last two share an edge/point with the big cube, facing no island.
        edge = cell(3, 4, 4, 1, "solid")
        corner = cell(3, 4, 4, 4, "solid")
        query = walk(fine[::-1] + [big, edge, corner])
        result = connected_cell_regions({"max_depth": 3}, query)
        self.assertTrue(result["complete"])
        self.assertEqual(result["contact_tests"], 4)
        self.assertEqual(sorted(c["cell_count"] for c in result["components"]), [1, 1, 5])

    def test_uncertain_bridge_and_node_frontier_have_inner_and_outer_semantics(self):
        tree = {"max_depth": 2, "default_leaf_state": "empty"}
        left = cell(2, 0, 0, 0, "solid")
        right = cell(2, 2, 0, 0, "solid")
        middle = cell(2, 1, 0, 0, "unknown")
        for state in ("unknown", "boundary", "mixed", "frontier"):
            with self.subTest(state=state):
                cells = [left, right]
                frontier = []
                if state == "frontier":
                    frontier.append({"depth": 2, "morton": middle["morton"]})
                else:
                    cells.append({**middle, "state": state})
                inner = connected_cell_regions(tree, walk(cells, frontier), state="solid")
                outer = connected_cell_regions(tree, walk(cells, frontier), state="possible_material")
                self.assertEqual(inner["component_count"], 2)
                self.assertEqual(outer["component_count"], 1)
                self.assertTrue(inner["partition_complete"] and outer["partition_complete"])
                self.assertFalse(inner["complete"] or outer["complete"])
                self.assertEqual(outer["uncertain_cell_count"], 1)

    def test_budget_limits_contacts_reports_incomplete_partition(self):
        query = walk([cell(2, x, 0, 0, "empty") for x in range(4)])
        for limit in range(4):
            result = connected_cell_regions({"max_depth": 2}, query, state="empty",
                                            max_contacts=limit)
            self.assertEqual(result["contact_tests"], limit)
            self.assertEqual(result["component_count"], 4 - limit)
            self.assertEqual(result["complete"], limit == 3)
            self.assertEqual(result["partition_complete"], limit == 3)
            if limit < 3:
                self.assertEqual(result["stop_reason"], "contact_budget_reached")

    def test_empty_domain_implicit_occupancy_and_component_reuse(self):
        tree = {"max_depth": 1, "default_leaf_state": "empty"}
        nodes = {(0, 0): {"child_mask": 1}, (1, 0): {"state": "unknown"}}
        def read(depth, key):
            return nodes[depth, key]
        visited = walk_selection(tree, read)
        guaranteed = connected_cell_regions(tree, visited, state="empty")
        possible = connected_cell_regions(tree, visited, state="possible_empty")
        self.assertEqual(guaranteed["components"][0]["cell_count"], 7)
        self.assertEqual(possible["components"][0]["regions"], [{"depth": 0, "morton": 0}])
        self.assertEqual(walk_selection(tree, read, possible["components"][0]["regions"]), visited)
        empty = connected_cell_regions(tree, walk_selection(tree, read, []))
        self.assertTrue(empty["complete"])
        self.assertEqual(empty["component_count"], 0)
        self.assertEqual(connected_cell_regions(tree, visited, state="boundary")["component_count"], 0)
        for options in ({"state": "mixed"}, {"state": []}, {"max_contacts": -1},
                        {"max_contacts": True}, {"max_contacts": 1_000_001}):
            with self.assertRaises(WorldError):
                connected_cell_regions(tree, visited, **options)
