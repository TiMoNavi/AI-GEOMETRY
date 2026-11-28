import math
import random
import unittest

from angrid.core.errors import WorldError
from angrid.geometry.assets.voxel_assets import _morton_path
from angrid.geometry.queries.cell_measurements import measure_selection
from angrid.geometry.queries.cell_section_search import find_cell_sections
from angrid.geometry.queries.cell_selection import walk_selection


TREE = {"origin_m": [-1, 2, 3], "root_size_m": 4., "max_depth": 2}


def walk(cells, frontier=()):
    return {"cells": cells, "frontier": frontier}


def cell(x, y, z, state, depth=2):
    return {"depth": depth, "morton": _morton_path((x, y, z), depth), "state": state}


class CellSectionSearchTests(unittest.TestCase):
    def test_disconnected_matches_and_hollow_sections(self):
        # A frame with a 2x2 hole, a filled layer, then the same frame again.
        cells = [cell(x, y, z, "solid") for x in range(4) for y in range(4)
                 for z in range(3) if z == 1 or x in (0, 3) or y in (0, 3)]
        result = find_cell_sections(TREE, walk(cells), axis="z", target_area_m2=12)
        self.assertEqual([band["position_range_m"] for band in result["bands"]], [[3, 4], [5, 6]])
        self.assertEqual(result["certified_band_count"], 2)
        self.assertEqual(result["possible_band_count"], 0)
        self.assertTrue(all(not band["upper_inclusive"] for band in result["bands"]))

    def test_unknown_and_frontier_are_candidates_but_exclusion_needs_no_exact_area(self):
        solid = cell(0, 0, 0, "solid", depth=1)
        unread = {"depth": 1, "morton": 7}
        partial = walk([solid, cell(1, 0, 0, "boundary", depth=1)], [unread])
        result = find_cell_sections(TREE, partial, axis="z", target_area_m2=4)
        self.assertEqual([b["area_interval_m2"] for b in result["bands"]], [[4, 8], [0, 4]])
        self.assertEqual(result["status"], "possible")
        self.assertEqual(result["frontier_count"], 1)
        priority = result["priority_recheck"]
        self.assertEqual(priority["area_interval_m2"], [4, 8])
        self.assertEqual(priority["largest_cells_at_sample"][0]["state"], "boundary")
        self.assertEqual(priority["largest_cells_at_sample"][0]["area_uncertainty_upper_m2"], 4)
        self.assertEqual(find_cell_sections(TREE, partial, axis="z", target_area_m2=9)["status"], "excluded")

    def test_clipping_at_shared_face_root_top_and_outside_root(self):
        value = walk([cell(0, 0, 0, "solid", depth=1)])
        def bands(area, lo, hi):
            return find_cell_sections(TREE, value, axis="z", target_area_m2=area, position_range_m=[lo, hi])["bands"]
        self.assertEqual(bands(4, 4.5, 5)[0]["position_range_m"], [4.5, 5])
        self.assertFalse(bands(4, 4.5, 5)[0]["upper_inclusive"])
        self.assertEqual(bands(4, 5, 5), [])
        self.assertEqual(bands(4, 4, 4)[0]["sample_position_m"], 4)
        self.assertTrue(bands(0, 7, 7)[0]["upper_inclusive"])
        outside = bands(0, 1, 4)
        self.assertEqual(outside[0]["position_range_m"], [1, 3])
        self.assertFalse(outside[0]["upper_inclusive"])
        outside = bands(0, 7., math.nextafter(7., 8.))
        self.assertFalse(outside[-1]["lower_inclusive"])
        self.assertEqual(outside[-1]["sample_position_m"], math.nextafter(7., 8.))

    def test_axis_roundtrip_against_single_plane_measurements(self):
        rng = random.Random(132)
        cells = [cell(x, y, z, rng.choice(("solid", "boundary", "empty", "unknown")))
                 for x in range(4) for y in range(4) for z in range(4)]
        selected = walk(cells)
        for i, axis in enumerate("xyz"):
            start = TREE["origin_m"][i]
            for target in range(17):
                result = find_cell_sections(TREE, selected, axis=axis, target_area_m2=target)
                for band in result["bands"]:
                    measured = measure_selection(TREE, selected, axis=axis, slice_m=band["sample_position_m"])
                    self.assertEqual(measured["section"]["area_interval_m2"], band["area_interval_m2"])
                for plane in (start, start+.5, start+1, start+2.5, start+3, start+4):
                    inside = False
                    for band in result["bands"]:
                        lo, hi = band["position_range_m"]
                        if lo <= plane and (plane < hi or (hi == plane and band["upper_inclusive"])):
                            inside = True
                    observed = measure_selection(TREE, selected, axis=axis, slice_m=plane)
                    low, high = observed["section"]["area_interval_m2"]
                    self.assertEqual(inside, low <= target <= high)

    def test_compressed_root_cost_is_one_segment(self):
        tree = {**TREE, "max_depth": 17}
        result = find_cell_sections(tree, walk([{"depth": 0, "morton": 0, "state": "solid"}]),
                                    axis="z", target_area_m2=16)
        self.assertEqual(result["profile_segments"], 1)
        self.assertEqual(result["status"], "certified")
        self.assertEqual(result["bands"][0]["area_interval_m2"], [16, 16])

    def test_pruned_walk_matches_full_bands_and_rejects_searches_beyond_its_coverage(self):
        tree = {**TREE, "default_leaf_state": "empty"}
        rng = random.Random(28)
        leaves = [rng.choice(("solid", "empty", "boundary")) for _ in range(64)]
        def read_node(depth, morton):
            return {"state": leaves[morton]} if depth == 2 else {"child_mask": 255}
        full = walk_selection(tree, read_node)
        for index, axis in enumerate("xyz"):
            start = TREE["origin_m"][index]
            for a, b in ((-3, -1), (-1, 1), (0.5, 1), (1, 1), (.75, 1.75), (4, 4)):
                window = [start + a, start + b]
                pruned = walk_selection(tree, read_node, slice_axis=axis, position_range_m=window)
                self.assertLess(pruned["node_reads"], full["node_reads"])
                for target in (0, 1, 6, 16):
                    expected = find_cell_sections(tree, full, axis=axis, target_area_m2=target,
                                                  position_range_m=window)
                    actual = find_cell_sections(tree, pruned, axis=axis, target_area_m2=target)
                    self.assertEqual(actual, expected)
        for mismatch in ({"axis": "y"}, {"axis": "z", "position_range_m": [0, 7]}):
            with self.subTest(mismatch=mismatch), self.assertRaisesRegex(WorldError, "coverage"):
                find_cell_sections(tree, pruned, target_area_m2=0, **mismatch)

    def test_invalid_parameters_and_sliced_walk(self):
        for options in ({"axis": "q"}, {"target_area_m2": -1}, {"target_area_m2": True},
                        {"position_range_m": [3, 2]}, {"position_range_m": [math.nan, 4]}):
            args = {"axis": "x", "target_area_m2": 1, **options}
            with self.subTest(args=args), self.assertRaises(WorldError):
                find_cell_sections(TREE, walk([]), **args)
        with self.assertRaises(WorldError):
            find_cell_sections(TREE, {**walk([]), "slice": {"axis": "z", "position_m": 3}},
                               axis="z", target_area_m2=0)
