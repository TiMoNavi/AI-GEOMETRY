import math
import unittest

from angrid.geometry.queries.cell_slice import slice_area_profile, slice_cells


class CellSliceTests(unittest.TestCase):
    def setUp(self):
        # The lower z slab contains one certain square and three unknown squares.
        # The upper slab is explicitly empty except for a single boundary square.
        self.tree = {"origin_m": [-1, 2, 4], "root_size_m": 2, "max_depth": 1,
                     "default_leaf_state": "unknown", "nodes": [
                         {"depth": 0, "morton": 0, "child_mask": 0b11110001},
                         {"depth": 1, "morton": 0, "state": "solid"},
                         {"depth": 1, "morton": 4, "state": "boundary"},
                         *({"depth": 1, "morton": key, "state": "empty"} for key in (5, 6, 7))]}

    def test_grid_faces_have_one_owner_and_root_top_is_included(self):
        for plane, bounds in [(3.5, [0, 0]), (4, [1, 4]), (math.nextafter(5, 4), [1, 4]),
                              (5, [0, 1]), (6, [0, 1]), (math.nextafter(6, 7), [0, 0])]:
            with self.subTest(plane=plane):
                self.assertEqual(slice_cells(self.tree, "z", plane)["area_interval_m2"], bounds)

    def test_all_axis_profiles_match_exhaustive_sections(self):
        for axis, coord in zip("xyz", self.tree["origin_m"]):
            profile = slice_area_profile(self.tree, axis)
            for layer in range(2):
                reference = slice_cells(self.tree, axis, coord + layer + .5, exhaustive=True)
                self.assertEqual(profile["area_intervals_m2"][layer], reference["area_interval_m2"])
                self.assertEqual(profile["stored_node_reads"], len(self.tree["nodes"]))

    def test_query_events_certify_the_result_without_reading_pruned_nodes(self):
        reads, events = [], []
        nodes = {(n["depth"], n["morton"]): n for n in self.tree["nodes"]}
        def read(depth, key):
            reads.append((depth, key))
            return nodes[depth, key]
        result = slice_cells(self.tree, "z", 4.5, read_node=read, record=events.append)
        self.assertEqual(reads, [(0, 0), (1, 0)])
        self.assertEqual(result["visited_cells"], len(events))
        self.assertEqual(result["area_interval_m2"], events[-1]["global_area_interval_m2"])
        self.assertEqual([e["op"] for e in events].count("prune"), 4)
        for prev, step in zip(events, events[1:]):
            left, right = prev["global_area_interval_m2"]
            low, high = step["global_area_interval_m2"]
            self.assertLessEqual(left, low)
            self.assertGreaterEqual(right, high)
            self.assertLessEqual(low, result["area_interval_m2"][0])
            self.assertGreaterEqual(high, result["area_interval_m2"][1])

    def test_target_and_compressed_solid(self):
        result = slice_cells(self.tree, "z", 4.5, target_area_m2=.9)
        self.assertEqual(result["target_status"], "above")
        self.assertLess(result["visited_cells"], slice_cells(self.tree, "z", 4.5)["visited_cells"])
        self.assertEqual(slice_cells(self.tree, "z", 4.5, target_area_m2=1)["target_status"], "possible")
        self.tree.update(max_depth=3, nodes=[{"depth": 0, "morton": 0, "state": "solid"}])
        profile = slice_area_profile(self.tree, "y")
        self.assertEqual(profile["visited_cells"], 1)
        self.assertEqual(profile["area_intervals_m2"], [[4, 4]] * 8)
