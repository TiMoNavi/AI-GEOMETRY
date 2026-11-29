from itertools import product
from contextlib import closing
from unittest import TestCase
from unittest.mock import patch

from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.errors import WorldError
from angrid.core.world import read_json
from angrid.geometry.assets.voxel_assets import _cell_bounds, _decode_morton, _morton_path
from angrid.geometry.queries.cell_layer_tracking import broad_layer_footprint, track_cell_layers
from angrid.geometry.queries.cell_passage import check_cell_passage
from angrid.geometry.queries.cell_selection import walk_selection


TREE = {"max_depth": 3, "origin_m": [0, 0, 0], "root_size_m": 8}
ROOT = {"depth": 0, "morton": 0}


def cell(x, y, z, *, state="empty", depth=3):
    return {"depth": depth, "morton": _morton_path((x, y, z), depth), "state": state}


def walk(cells, frontier=()):
    return {"cells": list(cells), "frontier": list(frontier), "complete": not frontier}


class PassageTests(TestCase):
    def passage(self, cells, **kwargs):
        return check_cell_passage(TREE, walk(cells), axis="x", region=kwargs.pop("region", ROOT), **kwargs)

    def test_through_blind_and_detour_outside_local_cube(self):
        tunnel = [cell(x, 0, 0) for x in range(8)]
        result = self.passage(tunnel)
        self.assertEqual(result["status"], "through")
        self.assertEqual([c["morton"] for c in result["witness_path"]], [c["morton"] for c in tunnel])
        self.assertEqual(self.passage(tunnel[:4] + tunnel[5:])["status"], "blocked")
        # Inside a 4x4x4 region there are blind entrances at x=0 and x=3.
        # A known exterior strip at y=4 would otherwise connect them.
        outside = [cell(x, 4, 0) for x in range(4)]
        mouths = [cell(0, 3, 0), cell(3, 3, 0)]
        self.assertEqual(self.passage(outside + mouths, region={"depth": 1, "morton": 0})["status"], "blocked")

    def test_frontier_candidate_and_unfinished_graph_cannot_prove_closure(self):
        uncertain = cell(3, 0, 0)
        del uncertain["state"]
        cells = [cell(x, 0, 0) for x in range(8) if x != 3]
        result = check_cell_passage(TREE, walk(cells, [uncertain]), axis="x", region=ROOT)
        self.assertEqual(result["status"], "unresolved")
        self.assertEqual(result["recheck_regions"], [uncertain])
        self.assertEqual(result["unread_regions"], [uncertain])
        self.assertEqual(result["refinement_regions"], [])
        self.assertIsNone(result["retry_max_contacts"])
        self.assertEqual(result["witness_kind"], "possible_empty")
        result = self.passage(cells + [{**uncertain, "state": "empty"}], max_contacts=1)
        self.assertEqual((result["status"], result["stop_reason"]), ("unresolved", "contact_budget_reached"))
        self.assertEqual(result["recheck_regions"], [])
        self.assertTrue(result["contact_budget_exhausted"])
        self.assertGreater(result["retry_max_contacts"], 1)
        result = self.passage(cells + [{**uncertain, "state": "boundary"}])
        self.assertEqual(result["refinement_regions"], [uncertain])
        self.assertEqual(result["unread_regions"], [])

    def test_coarse_fine_and_corner_contact(self):
        self.assertEqual(self.passage([cell(0, 0, 0, depth=1)] +
                                      [cell(x, 3, 3) for x in range(4, 8)])["status"], "through")
        self.assertEqual(self.passage([cell(0, 0, 0, depth=1), cell(1, 1, 1, depth=1)])["status"], "blocked")
        for axis in "xyz":
            result = check_cell_passage(TREE, walk([{**ROOT, "state": "empty"}]), axis=axis,
                                        region={"depth": 1, "morton": 7}, max_contacts=0)
            self.assertEqual(result["witness_path"], [{"depth": 1, "morton": 7}])

    def test_prefers_the_route_with_fewer_uncertain_cells_to_recheck(self):
        direct = [cell(x, 0, 0, state="unknown" if x in (3, 4) else "empty") for x in range(8)]
        # A separate, longer corridor needs just one local observation.
        detour = [cell(x, 4 if 2 <= x <= 5 else 3, 0, state="unknown" if x == 2 else "empty")
                  for x in range(8)]
        detour.extend([cell(2, 3, 0), cell(5, 3, 0)])
        result = self.passage(direct + detour)
        self.assertEqual(result["status"], "unresolved")
        self.assertEqual(result["refinement_regions"], [{"depth": 3, "morton": _morton_path((2, 4, 0), 3)}])


class LayerTrackingTests(TestCase):
    def test_roi_clips_a_coarse_leaf_to_intersecting_finest_cells(self):
        box = [[1, 2.25, 3], [3, 3.5, 4]]
        expected = {(x, y, 3) for x in (1, 2) for y in (2, 3)}
        for root_state, clipped_state in (("solid", "solid"), ("boundary", "unknown")):
            reads = []

            def node(depth, morton):
                reads.append((depth, morton))
                return {"state": root_state}

            data = walk_selection(TREE, node, local_box_m=box, positions_m=[3.25, 3.75])
            self.assertEqual(reads, [(0, 0)])
            self.assertEqual({tuple(_decode_morton(c["morton"], c["depth"])) for c in data["cells"]}, expected)
            self.assertEqual({(c["depth"], c["state"], c["evidence_depth"], c["evidence_morton"])
                              for c in data["cells"]}, {(3, clipped_state, 0, 0)})
            if root_state == "boundary":
                args = dict(axis="z", positions_m=[3.25, 3.75])
                known = track_cell_layers(TREE, data, state="solid", **args)
                possible = track_cell_layers(TREE, data, state="possible_material", **args)
                self.assertEqual([l["component_count"] for l in known["layers"]], [0, 0])
                self.assertEqual(len(possible["transitions"][0]["links"]), 1)
                self.assertEqual(possible["transitions"][0]["links"][0]["evidence"], "projected_overlap_only")

    def test_deferred_roi_stays_in_box_and_exterior_touches_read_nothing(self):
        def node(d, m):
            return {"child_mask": 255} if d < 3 else {"state": "solid"}

        cube = [[0, 0, 0], [1, 1, 1]]
        partial = walk_selection(TREE, node, max_nodes=1, local_box_m=cube, positions_m=[.25, .75])
        self.assertTrue(partial["frontier"])
        for region in partial["frontier"]:
            self.assertEqual(_decode_morton(region["morton"], region["depth"]), [0, 0, 0])
        report = track_cell_layers(TREE, partial, axis="z", state="possible_material", positions_m=[.25, .75])
        self.assertFalse(report["associations_complete_for_cover"])
        self.assertEqual(report["unread_regions"], partial["frontier"])
        for layer in report["layers"]:
            self.assertEqual((layer["component_scope"], layer["components"]), ("partial_window", []))
        outside = walk_selection(TREE, lambda *_: self.fail("outside box triggered a node read"),
                                 local_box_m=[[8, 0, 0], [9, 1, 1]], positions_m=[.25, .75])
        self.assertEqual((outside["cells"], outside["frontier"], outside["node_reads"]), ([], [], 0))
        report = track_cell_layers(TREE, outside, axis="z", state="possible_material", positions_m=[.25, .75])
        self.assertEqual([l["component_count"] for l in report["layers"]], [0, 0])

    def test_summary_matches_full_topology_in_the_selected_box_through_public_tool(self):
        with closing(Session(read_json(EMPTY_WORLD))) as session:
            def call(name, **args):
                reply = session.invoke(name, args, expected_revision=session.revision)
                self.assertEqual(reply["status"], "ok", reply.get("error"))
                return reply["result"]

            asset = call("geometry-create-plate", width_m=1, depth_m=1, thickness_m=1, voxel_size_m=.125)
            call("instantiate_geometry_asset", base_version=0, entity_id="block", asset_ref=asset["asset_ref"],
                 translation_m=[4, 2, 1])
            box = [[.125, .125, 0], [.75, .75, 1]]
            posts = product((1, 5), (1, 5), (2, 4))
            slab = product(range(1, 6), range(1, 6), (3,))
            regions = [{"depth": 3, "morton": _morton_path(xyz, 3)} for xyz in (*posts, *slab)]
            args = dict(selection={"entity_id": "block", "part_id": "plate", "regions": regions}, axis="z",
                        positions_m=[.25, .375, .5], local_box_m=box)
            full = call("geometry-track-cell-layers", detail="regions", **args)
            summary = call("geometry-track-cell-layers", detail="summary", **args)
            self.assertEqual(full["transitions"], summary["transitions"])
            self.assertEqual([l["component_count"] for l in full["layers"]], [4, 1, 4])
            self.assertEqual(len(full["transitions"][0]["merge_candidates"]), 1)
            self.assertEqual(len(full["transitions"][1]["split_candidates"]), 1)
            self.assertEqual(full["associations_complete_for_cover"], summary["associations_complete_for_cover"])
            tree = {"origin_m": full["root_origin_m"], "root_size_m": full["root_size_m"]}
            for detailed, compact in zip(full["layers"], summary["layers"], strict=True):
                self.assertEqual({k: v for k, v in detailed.items() if k != "components"},
                                 {k: v for k, v in compact.items() if k != "components"})
                for sampled, part in zip(detailed["components"], compact["components"], strict=True):
                    addresses = sampled["selection"]["regions"]
                    self.assertNotIn("selection", part)
                    self.assertIn(part["witness_region"], addresses)
                    self.assertEqual((part["id"], part["cell_count"]), (sampled["id"], sampled["cell_count"]))
                    boxes = [_cell_bounds(tree, r["depth"], r["morton"]) for r in addresses]
                    self.assertEqual(part["bounds_m"], [
                        [min(b[0][i] for b in boxes) for i in range(3)],
                        [max(b[1][i] for b in boxes) for i in range(3)]])

    def test_large_layer_queries_distinguish_the_part_envelope_from_local_features(self):
        tree = {"max_depth": 7, "root_size_m": 16, "origin_m": [-8, -8, -8]}
        bounds = {"min": [-4, 2, 1], "max": [4, 6, 1.5]}
        self.assertEqual(broad_layer_footprint(tree, bounds, None, "z", [-10, 1.01, 1.02, 1.38, 9]), 4096)
        # A genuinely narrow strip still spans the plate's full thickness.
        self.assertEqual(broad_layer_footprint(tree, bounds, [[-1, 2, .5], [-.5, 6, 2]], "z", [1, 1.4]), 0)

        with closing(Session(read_json(EMPTY_WORLD))) as session:
            def call(name, **args):
                return session.invoke(name, args, expected_revision=session.revision)

            asset = call("geometry-create-plate", width_m=4, depth_m=4, thickness_m=1, voxel_size_m=.125)["result"]
            call("instantiate_geometry_asset", base_version=0, entity_id="p", asset_ref=asset["asset_ref"],
                 translation_m=[6, -3, 7])
            selection = {"entity_id": "p", "part_id": "plate"}
            args = dict(selection=selection, axis="z", positions_m=[.05, .2, .4, .6, .8], max_nodes=16384,
                        local_box_m=[[.01, .01, .01], [3.99, 3.99, .99]])
            name = "geometry-track-cell-layers"
            with patch.object(session._store, "_cached_node", side_effect=AssertionError("unexpected node read")):
                self.assertIn("whole_layer_sections", call(name, scan_scope="local", **args)["error"])
            for scope, box in (("local", [[.5, .5, 0], [.8, .8, 1]]),
                               ("whole_layer_sections", args["local_box_m"])):
                reply = call(name, **{**args, "local_box_m": box}, scan_scope=scope)
                self.assertEqual(reply["status"], "ok", reply.get("error"))
                self.assertTrue(reply["result"]["traversal"]["complete"])

    def test_sampled_planes_prune_before_read_and_match_range(self):
        positions = [0, .5, 4, 8]
        def full_node(d, m):
            return {"child_mask": 255} if d < TREE["max_depth"] else {"state": "solid"}

        for normal, axis in enumerate("xyz"):
            def sampled_node(d, m):
                axial = _decode_morton(m, d)[normal]
                self.assertIn(axial, {p >> (3 - d) for p in (0, 4, 7)})
                return full_node(d, m)

            sparse = walk_selection(TREE, sampled_node, slice_axis=axis, positions_m=positions)
            full = walk_selection(TREE, full_node, slice_axis=axis, position_range_m=[0, 8])
            self.assertEqual(sparse["sample_planes"]["finest_layers"], [0, 4, 7])
            self.assertLess(sparse["node_reads"], full["node_reads"])
            self.assertEqual(len(sparse["cells"]), 3 * 64)
            def track(data):
                return track_cell_layers(TREE, data, axis=axis, positions_m=positions)
            self.assertEqual(track(sparse), track(full))
            with self.assertRaises(WorldError):
                track_cell_layers(TREE, sparse, axis=axis, positions_m=[1, 4])
            with self.assertRaises(WorldError):
                check_cell_passage(TREE, sparse, axis=axis, region=ROOT)

            partial = walk_selection(TREE, sampled_node, max_nodes=18, slice_axis=axis, positions_m=positions)
            resumed = walk_selection(TREE, sampled_node, partial["frontier"], slice_axis=axis, positions_m=positions)
            combined = partial["cells"] + resumed["cells"]
            self.assertEqual(sorted(c["morton"] for c in combined), sorted(c["morton"] for c in sparse["cells"]))

    def test_sampled_frontier_limits_regions_and_skips_exterior(self):
        def fail_read(*_):
            self.fail("no node reads expected")

        extr = walk_selection(TREE, fail_read, positions_m=[-1, 9])
        self.assertEqual((extr["cells"], extr["frontier"], extr["node_reads"]), ([], [], 0))
        matched = {"depth": 2, "morton": _morton_path((0, 0, 0), 2)}
        skipped = {"depth": 2, "morton": _morton_path((0, 0, 2), 2)}
        partial = walk_selection(TREE, fail_read, [matched, skipped], 0, positions_m=[.5, 7.5])
        self.assertEqual(partial["frontier"], [matched])
        self.assertEqual(partial["regions"], [matched])
        result = track_cell_layers(TREE, partial, axis="z", positions_m=[0, .75, 8], state="possible_material")
        self.assertEqual(result["unread_regions"], [matched])
        self.assertEqual([layer["component_count"] for layer in result["layers"]], [1, 1, 0])
        with self.assertRaises(WorldError):
            walk_selection(TREE, fail_read, slice_m=0, positions_m=[.5, 7.5])

    def test_four_supports_merge_and_split(self):
        posts = [cell(x, y, z, state="solid") for x, y, z in product((1, 3), (1, 3), (0, 2))]
        horizontal = [cell(x, y, 1, state="solid") for x, y in product(range(1, 4), repeat=2)]
        report = track_cell_layers(TREE, walk(posts + horizontal), axis="z", positions_m=[.5, 1, 2])
        self.assertEqual(report["status"], "complete")
        self.assertEqual([layer["component_count"] for layer in report["layers"]], [4, 1, 4])
        first, second = report["transitions"]
        self.assertEqual(len(first["merge_candidates"][0]["from_components"]), 4)
        self.assertEqual(len(second["split_candidates"][0]["to_components"]), 4)
        self.assertTrue(all(link["evidence"] == "confirmed_contiguous_cells" for link in first["links"]))

    def test_same_projection_with_intervening_void_is_only_a_candidate(self):
        states = walk([cell(0, 1, 2, state="solid"), cell(6, 1, 2, state="solid")])
        report = track_cell_layers(TREE, states, axis="x", positions_m=[0, 6])
        self.assertEqual(report["transitions"][0]["links"][0]["evidence"], "projected_overlap_only")
        with_gap = track_cell_layers(TREE, states, axis="x", positions_m=[0, 3.5, 6])
        self.assertEqual([t["links"] for t in with_gap["transitions"]], [[], []])

    def test_coarse_continuity_budget_uncertain_and_root_boundaries(self):
        frontier = [cell(7, 7, 7, state="unknown")]
        states = walk([cell(0, 0, 0, depth=1, state="solid")], frontier)
        report = track_cell_layers(TREE, states, axis="y", state="possible_material", positions_m=[-1, 0, 3, 8, 9])
        self.assertEqual([r["component_count"] for r in report["layers"]], [0, 1, 1, 1, 0])
        self.assertEqual(report["transitions"][1]["links"][0]["evidence"], "confirmed_contiguous_cells")
        self.assertEqual(report["unread_regions"], [{"depth": 3, "morton": 511}])
        self.assertEqual(report["refinement_regions"], [])
        self.assertTrue(report["associations_complete_for_cover"])
        limited = track_cell_layers(TREE, states, axis="y", positions_m=[1, 2], max_contacts=0)
        self.assertEqual(limited["status"], "partial")
        self.assertFalse(limited["transitions"][0]["overlap_enumeration_complete"])
        self.assertEqual(limited["retry_max_contacts"], 1)
        self.assertTrue(limited["contact_budget_exhausted"])
        self.assertEqual(limited["recheck_regions"], [])

    def test_reject_different_walk_window_and_invalid_positions(self):
        data = {**walk([]), "position_range": {"axis": "x", "position_range_m": [1, 2]}}
        for axis, planes in (("y", [1, 2]), ("x", [0, 2]), ("x", [2, 1]), ("x", [1, 1])):
            with self.subTest(axis=axis, planes=planes), self.assertRaises(WorldError):
                track_cell_layers(TREE, data, axis=axis, positions_m=planes)
