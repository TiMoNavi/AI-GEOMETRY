import math
from unittest import TestCase

from angrid.core.errors import WorldError
from angrid.geometry.assets.voxel_assets import _decode_morton
from angrid.geometry.queries.cell_selection import normalize_regions, regions_covering_local_box, regions_fill_window, walk_selection


def address(depth, morton):
    return {"depth": depth, "morton": morton}


def test_region_union_scope_counts_only_selected_cells_within_the_thin_part():
    # The object fills a thin slab in octant 0 of a padded octree root.
    slab = [(0, 1), (0, 8), (0, 8)]
    assert regions_fill_window([address(1, 0)], 4, 4, slab)
    assert not regions_fill_window([address(4, 0), address(4, 432)], 4, 4, slab)


def finest_keys(regions):
    """Expand small test regions to depth 3, keeping duplicates for overlap checks."""
    keys = []
    for region in regions:
        count = 8 ** (3 - region["depth"])
        start = region["morton"] * count
        keys.extend(range(start, start + count))
    return sorted(keys)


class CellSelectionTests(TestCase):
    def setUp(self):
        self.tree = {"max_depth": 3, "default_leaf_state": "unknown"}
        self.nodes = {
            (0, 0): {"child_mask": 0b1011},
            (1, 0): {"state": "solid"},
            (1, 1): {"child_mask": 1},
            (2, 8): {"state": "empty"},
            (1, 3): {"state": "boundary", "surface_refs": [123]},
        }
        self.reads = []

    def read(self, depth, morton):
        self.reads.append((depth, morton))
        return self.nodes[depth, morton]

    def test_canonical_union_normalizes_siblings_and_mixed_depth_overlap(self):
        all_octants = [address(3, i) for i in range(64)]
        inputs = [*reversed(all_octants), address(2, 0), address(2, 6),
                  address(2, 8), address(2, 8)]
        self.assertEqual(normalize_regions(inputs, 3), [address(1, 0), address(2, 8)])
        self.assertEqual(normalize_regions([*inputs, address(0, 0)], 3), [address(0, 0)])
        self.assertEqual(normalize_regions(None, 3), [address(0, 0)])
        empty = walk_selection(self.tree, self.read, [])
        self.assertTrue(empty["complete"])
        self.assertEqual((empty["cells"], empty["node_reads"]), ([], 0))

    def test_local_box_maps_directly_to_conservative_coarse_morton_regions(self):
        tree = {"origin_m": [-4, -4, -4], "root_size_m": 8, "max_depth": 3}
        regions = regions_covering_local_box(tree, [[-.5, -.5, -.5], [.5, .5, .5]], 2)
        self.assertEqual(len(regions), 8)
        self.assertEqual({tuple(_decode_morton(address_value["morton"], address_value["depth"]))
                          for address_value in regions},
                         {(x, y, z) for x in (1, 2) for y in (1, 2) for z in (1, 2)})
        self.assertEqual(regions_covering_local_box(tree, [[5, 0, 0], [6, 1, 1]], 2), [])
        with self.assertRaisesRegex(WorldError, r"512 cells at depth 3.*depth 1 \(8 cells\)"):
            regions_covering_local_box(tree, [[-4, -4, -4], [4, 4, 4]], 3, max_regions=10)

    def test_spatial_clipping_preserves_actual_leaf_and_never_creates_evidence(self):
        regions = [address(3, 3), address(3, 1), address(1, 3),
                   address(3, 150), address(2, 8)]
        result = walk_selection(self.tree, self.read, regions)
        by_region = {(c["depth"], c["morton"]): c for c in result["cells"]}
        self.assertEqual(by_region[3, 3], {**address(3, 3), "state": "solid",
                                         "evidence_depth": 1, "evidence_morton": 0})
        self.assertEqual(by_region[3, 150], {**address(3, 150), "state": "unknown",
                                            "evidence_depth": 1, "evidence_morton": 2})
        self.assertEqual(by_region[1, 3]["state"], "boundary")
        self.assertNotIn("surface_refs", by_region[1, 3])
        self.assertEqual(self.reads, [(0, 0), (1, 0), (1, 1), (2, 8), (1, 3)])
        clipped = walk_selection(self.tree, self.read, [address(3, 192)])
        self.assertEqual(clipped["cells"], [{**address(3, 192), "state": "unknown",
                                            "evidence_depth": 1, "evidence_morton": 3}])
        self.tree["default_leaf_state"] = "empty"
        implicit = walk_selection(self.tree, self.read, [address(3, 150)])
        self.assertEqual(implicit["cells"][0]["state"], "empty")

    def test_every_budget_preserves_the_exact_selection_and_reported_bounds(self):
        regions = [address(3, 3), address(3, 1), address(1, 1),
                   address(3, 150), address(3, 192), address(2, 8)]
        full = walk_selection(self.tree, self.read, regions)
        expected = finest_keys(full["regions"])
        prior_lower, prior_upper = set(), set(expected)
        for budget in range(full["visited_nodes"] + 1):
            with self.subTest(budget=budget):
                self.reads.clear()
                part = walk_selection(self.tree, self.read, regions, budget)
                self.assertLessEqual(part["node_reads"], budget)
                self.assertEqual(part["node_reads"], len(self.reads))
                self.assertEqual(part["visited_nodes"], budget)
                self.assertEqual(finest_keys(part["cells"] + part["frontier"]), expected)
                inside = set(finest_keys([c for c in part["cells"] if c["state"] == "solid"]))
                possible = set(finest_keys([c for c in part["cells"] if c["state"] != "empty"]
                                           + part["frontier"]))
                self.assertTrue(prior_lower <= inside <= possible <= prior_upper)
                prior_lower, prior_upper = inside, possible
                rest = walk_selection(self.tree, self.read, part["frontier"])
                for state in ("solid", "boundary", "empty", "unknown"):
                    assembled = [c for c in part["cells"] + rest["cells"] if c["state"] == state]
                    self.assertEqual(finest_keys(assembled), finest_keys(
                        [c for c in full["cells"] if c["state"] == state]))

    def test_stop_depth_only_limits_subdivision_inside_selected_roots(self):
        root = walk_selection(self.tree, self.read, stop_depth=0)
        self.assertEqual(root["cells"], [{**address(0, 0), "state": "mixed",
                                         "evidence_depth": 0, "evidence_morton": 0}])
        coarse = walk_selection(self.tree, self.read, [address(1, 1)], stop_depth=0)
        self.assertEqual(coarse["cells"][0]["state"], "mixed")
        self.assertEqual(coarse["cells"][0]["morton"], 1)
        self.assertEqual(coarse["cells"][0]["depth"], 1)
        fine = walk_selection(self.tree, self.read, [address(2, 9)], stop_depth=0)
        self.assertEqual(fine["regions"], [address(2, 9)])
        self.assertEqual(fine["cells"][0]["state"], "unknown")
        self.assertTrue(fine["complete"])

    def test_trace_reports_decisions_in_execution_order_with_slice_state_and_budget(self):
        self.tree.update(origin_m=[0, 0, 0], root_size_m=8)
        events = []
        result = walk_selection(self.tree, self.read, max_nodes=4, slice_m=.5,
                                accepted_states={"empty"}, events=events)
        self.assertEqual([(e["action"], e["depth"], e["morton"], e["reason"]) for e in events[:9]], [
            ("expand", 0, 0, "stored_children"),
            *(("prune", 1, i, "axial_filter") for i in (7, 6, 5, 4)),
            ("prune", 1, 0, "state_filter"), ("expand", 1, 1, "stored_children"),
            ("prune", 2, 15, "axial_filter"), ("prune", 2, 14, "axial_filter")])
        self.assertEqual(self.reads, [(0, 0), (1, 0), (1, 1), (2, 8)])
        self.assertEqual([(e["depth"], e["morton"]) for e in events if e["action"] == "select"], [(2, 8)])
        self.assertEqual([{k: e[k] for k in ("depth", "morton")} for e in events if e["action"] == "defer"],
                         result["frontier"])
        self.assertEqual(result["state_filter_counts"], {"solid": 1})
        decisions = [e for e in events if e["action"] in ("select", "expand") or e["reason"] == "state_filter"]
        self.assertEqual(len(decisions), result["visited_nodes"])
        self.assertEqual(events[-1]["action"], "defer")

    def test_trace_coarse_leaf_clips_at_actual_evidence_and_does_not_truncate_at_4096(self):
        events = []
        clipped = walk_selection(self.tree, self.read, [address(3, 192)], events=events)
        self.assertEqual([(e["action"], e["depth"], e["state"]) for e in events],
                         [("expand", 0, "mixed"), ("expand", 1, "boundary"), ("select", 3, "unknown")])
        self.assertEqual(events[1]["reason"], "clip_to_requested_regions")
        self.assertEqual(clipped["cells"][0]["evidence_depth"], 1)
        events.clear()
        tree = {"max_depth": 4, "default_leaf_state": "empty"}
        def read(depth, morton):
            return {"child_mask": 255} if depth < 4 else {"state": "solid"}
        full = walk_selection(tree, read, max_nodes=5000, events=events)
        self.assertEqual(len(events), full["visited_nodes"])
        self.assertEqual(sum(e["action"] == "select" for e in events), 4096)
        self.assertEqual((len(events), events[-1]["morton"]), (4681, 4095))

    def test_plane_prunes_before_read_includes_top_and_respects_selected_roots(self):
        self.tree.update(origin_m=[-3, -1, 4], root_size_m=2)
        for plane in (5, 6):
            self.reads.clear()
            result = walk_selection(self.tree, self.read, slice_m=plane)
            self.assertEqual(self.reads, [(0, 0)])
            self.assertEqual([r["morton"] for r in result["cells"]], [4, 5, 6, 7])
        for plane in (math.nextafter(4, -math.inf), math.nextafter(6, math.inf)):
            empty = walk_selection(self.tree, self.read, slice_m=plane)
            self.assertEqual((empty["cells"], empty["frontier"], empty["node_reads"]), ([], [], 0))
        regions = [address(1, 4), address(1, 6), address(2, 8)]
        outside = walk_selection(self.tree, self.read, [address(1, 0)], slice_m=5)
        self.assertEqual(outside["node_reads"], 0)
        partial = walk_selection(self.tree, self.read, regions, 0, slice_m=5)
        self.assertEqual(partial["frontier"], regions[:2])
        # A slice through a larger solid only yields the requested smaller cubes on the plane.
        fine = walk_selection(self.tree, self.read, [address(3, 0), address(3, 4)], slice_m=4.25)
        self.assertEqual(fine["cells"], [{**address(3, 4), "state": "solid",
                                         "evidence_depth": 1, "evidence_morton": 0}])
        shallow = walk_selection(self.tree, self.read, stop_depth=1, slice_m=4.75)
        self.assertEqual([c["morton"] for c in shallow["cells"]], [0, 1, 2, 3])
        self.assertEqual(shallow["cells"][1]["state"], "mixed")

    def test_plane_frontier_contains_only_intersecting_regions_across_budgets_and_axes(self):
        self.tree.update(origin_m=[-3, -1, 4], root_size_m=2)
        for axis, origin, bit in zip("xyz", self.tree["origin_m"], (0, 1, 2)):
            plane = origin + 0.75
            args = {"slice_axis": axis, "slice_m": plane}
            full = walk_selection(self.tree, self.read, **args)
            for budget in range(full["visited_nodes"] + 1):
                part = walk_selection(self.tree, self.read, max_nodes=budget, **args)
                for region in part["frontier"] + part["cells"]:
                    depth, key = region["depth"], region["morton"]
                    axis_coord = sum(((key >> (3 * n + bit)) & 1) << n for n in range(depth))
                    width = 2 / (1 << depth)
                    self.assertLessEqual(origin + width * axis_coord, plane)
                    self.assertLess(plane, origin + width * (axis_coord + 1))
                rest = walk_selection(self.tree, self.read, part["frontier"], **args)
                self.assertCountEqual(part["cells"] + rest["cells"], full["cells"])

    def test_closed_axial_range_prunes_before_read_and_assigns_endpoint_layers(self):
        self.tree.update(origin_m=[-3, -1, 4], root_size_m=2)
        regions = [address(1, 4), address(1, 6), address(2, 8)]
        for interval in ([5., 5.], [5., 6.], [6., 9.]):
            self.reads.clear()
            full = walk_selection(self.tree, self.read, regions, position_range_m=interval)
            self.assertEqual(self.reads, [(0, 0)])
            self.assertEqual(full["regions"], regions[:2])
            partial = walk_selection(self.tree, self.read, regions, 0, position_range_m=interval)
            self.assertEqual(partial["frontier"], regions[:2])
        both = walk_selection(self.tree, self.read, position_range_m=[4.875, 5.])
        self.assertEqual({c["morton"] for c in both["cells"] if c["depth"] == 1}, set(range(8)) - {1})
        for interval in ([3., math.nextafter(4., -math.inf)], [math.nextafter(6., math.inf), 7.]):
            empty = walk_selection(self.tree, self.read, max_nodes=0, position_range_m=interval)
            self.assertEqual((empty["regions"], empty["frontier"], empty["node_reads"]), ([], [], 0))
            self.assertTrue(empty["complete"])

    def test_axial_range_frontier_matches_union_of_planes_at_every_budget(self):
        self.tree.update(origin_m=[-3, -1, 4], root_size_m=2)
        for axis, origin in zip("xyz", self.tree["origin_m"]):
            planes = [origin + i * .25 for i in (2, 3, 4)]
            args = {"slice_axis": axis, "position_range_m": [planes[0], planes[-1]]}
            full = walk_selection(self.tree, self.read, **args)
            selected = set()
            for plane in planes:
                sliced = walk_selection(self.tree, self.read, slice_axis=axis, slice_m=plane)
                selected.update((c["depth"], c["morton"]) for c in sliced["cells"])
            self.assertEqual({(c["depth"], c["morton"]) for c in full["cells"]}, selected)
            for budget in range(full["visited_nodes"] + 1):
                partial = walk_selection(self.tree, self.read, max_nodes=budget, **args)
                rest = walk_selection(self.tree, self.read, partial["frontier"], **args)
                self.assertCountEqual(partial["cells"] + rest["cells"], full["cells"])

    def test_invalid_addresses_budgets_and_missing_stored_data(self):
        for regions in ({}, [address(4, 0)], [address(2, 64)], [address(0, True)],
                        [address(-1, 0)], [{"morton": 0}], [address(True, 1)]):
            with self.subTest(regions=regions), self.assertRaises(WorldError):
                walk_selection(self.tree, self.read, regions)
        for options in ({"max_nodes": -1}, {"max_nodes": True}, {"stop_depth": 4},
                        {"stop_depth": False}, {"slice_axis": "q"}, {"slice_m": False},
                        {"slice_m": float("nan")}, {"position_range_m": [4, 3]},
                        {"position_range_m": [1, math.inf]}, {"position_range_m": []},
                        {"slice_m": 1, "position_range_m": [1, 2]}):
            with self.subTest(options=options), self.assertRaises(WorldError):
                walk_selection(self.tree, self.read, **options)
        with self.assertRaisesRegex(WorldError, "missing an explicitly stored node"):
            walk_selection(self.tree, lambda d, m: None)
