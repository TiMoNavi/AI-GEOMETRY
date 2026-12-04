"""Reusable voxel selections through the public Session dispatcher and SQLite."""

from contextlib import closing
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.world import read_json


class CellToolChainTests(unittest.TestCase):
    def invoke(self, session, name, **args):
        reply = session.invoke(name, args, expected_revision=session.revision)
        self.assertEqual(reply["status"], "ok", reply.get("error"))
        return reply["result"]

    def test_only_a_complete_broad_mixed_frontier_suggests_budgeted_ranking(self):
        with closing(Session(read_json(EMPTY_WORLD))) as session:
            plate = self.invoke(session, "geometry-create-plate", width_m=1, depth_m=1,
                                thickness_m=.3, voxel_size_m=.03125)
            self.invoke(session, "instantiate_geometry_asset", base_version=0, asset_ref=plate["asset_ref"],
                        entity_id="plate", translation_m=[0, 0, 0])
            query = {"selection": {"entity_id": "plate", "part_id": "plate"}, "states": ["mixed"]}
            small = self.invoke(session, "geometry-select-cells", depth=1, **query)
            broad = self.invoke(session, "geometry-select-cells", depth=2, **query)
            limited = self.invoke(session, "geometry-select-cells", depth=2, max_nodes=1, **query)
            inventory = self.invoke(session, "geometry-select-cells", depth=2, scan_scope="whole_cell_inventory", **query)
            self.assertEqual(broad["followup_hint"]["refinable_mixed_cells"], len(broad["cells"]))
            self.assertEqual(broad["followup_hint"]["tool"], "geometry-prioritize-cell-regions")
            for other in (small, limited, inventory):
                self.assertNotIn("followup_hint", other)

    def test_select_trace_binds_events_to_queried_pose_and_snapshot(self):
        with closing(Session(read_json(EMPTY_WORLD))) as session:
            plate = self.invoke(session, "geometry-create-plate", width_m=1, depth_m=1,
                                thickness_m=1, voxel_size_m=.125)
            self.invoke(session, "instantiate_geometry_asset", base_version=0, asset_ref=plate["asset_ref"],
                        entity_id="placed", translation_m=[2, 3, 4])
            self.invoke(session, "translate", base_version=1, ids=["placed"], delta=[10, 0, 0], unit="m")
            read = self.invoke(session, "geometry-select-cells", branch="main", step=1, depth=3, max_nodes=1,
                               selection={"entity_id": "placed", "part_id": "plate"})
            trace = read["operation_trace"]
            for key in ("branch", "step", "world_version", "geometry_version", "rotation_axes", "translation_m"):
                self.assertEqual(trace[key], read[key])
            self.assertEqual(trace["translation_m"], [2, 3, 4])
            self.assertEqual((trace["entity_id"], trace["part_id"], trace["asset_ref"]),
                             ("placed", "plate", plate["asset_ref"]))
            self.assertEqual(trace["tree"]["origin_m"], read["root_origin_m"])
            self.assertEqual(trace["tree"]["root_size_m"], read["root_size_m"])
            self.assertTrue(trace["capture_complete"])
            self.assertFalse(trace["traversal_complete"])
            self.assertEqual(trace["selected_count"], len(read["cells"]))
            self.assertEqual(trace["event_count"], 9)
            self.assertEqual([event["action"] for event in trace["events"]], ["expand"] + ["defer"] * 8)
            self.assertEqual([(a["operation"], a["start"], a["count"]) for a in trace["atoms"]],
                             [("geometry-select-cells", 0, 9)])

            measured = self.invoke(session, "geometry-measure-cells", branch="main", step=1, max_nodes=1,
                                   selection={"entity_id": "placed", "part_id": "plate"})
            trace = measured["operation_trace"]
            self.assertEqual([(a["operation"], a["start"], a["count"]) for a in trace["atoms"]],
                             [("geometry-select-cells", 0, 9), ("accumulate-cell-volume", 9, 8)])
            self.assertEqual(trace["translation_m"], [2, 3, 4])
            self.assertTrue(all(e["action"] == "accumulate" and e["reason"] == "unread_outer_only"
                                for e in trace["events"][9:]))
            self.assertEqual(trace["events"][-1]["volume_total_m3"], measured["volume_interval_m3"])

    def test_select_measure_extrude_reopen_place_and_verify(self):
        with TemporaryDirectory() as folder:
            db = Path(folder, "cell-chain.sqlite")
            with closing(Session(read_json(EMPTY_WORLD), db_path=db)) as session:
                plate = self.invoke(session, "geometry-create-plate", width_m=1, depth_m=1,
                                    thickness_m=1, voxel_size_m=.125)
                self.invoke(session, "instantiate_geometry_asset", base_version=0, asset_ref=plate["asset_ref"],
                            entity_id="plate", translation_m=[0, 0, 0])
                root = {"entity_id": "plate", "part_id": "plate"}
                with patch.object(session._store, "surface_bytes", side_effect=AssertionError("source read")):
                    coarse = self.invoke(session, "geometry-select-cells", selection=root, depth=1)
                    self.assertTrue(coarse["traversal"]["complete"])
                    self.assertEqual(coarse["selection"]["asset_ref"], plate["asset_ref"])
                    selected = self.invoke(session, "geometry-select-cells", selection=coarse["selection"],
                                           depth=3, states=["solid"])
                    self.assertTrue(selected["selection"]["regions"])
                    self.assertEqual(selected["state_filter"]["accepted_states"], ["solid"])
                    self.assertGreater(sum(selected["state_filter"]["excluded_counts_by_state"].values()), 0)
                    difference = self.invoke(session, "geometry-combine-cells", left=root,
                                             right=selected["selection"], operation="difference")
                    complement = self.invoke(session, "geometry-measure-cells", selection=difference["selection"])
                    self.assertEqual(complement["volume_interval_m3"], [0, 1 - .75**3])
                    groups = self.invoke(session, "geometry-group-cells", selection=selected["selection"])
                    self.assertEqual(groups["component_count"], 1)
                    region = groups["components"][0]["selection"]
                    value = self.invoke(session, "geometry-measure-cells", selection=region, slice_m=.5)
                    self.assertEqual(value["projection"]["area_interval_m2"], [.75**2] * 2)
                    self.assertEqual(value["section"]["area_interval_m2"], [.75**2] * 2)
                    before = session.world["version"]
                    result = self.invoke(session, "geometry-extrude-cells", selection=region, axis="z",
                                         start_m=.25, end_m=.75)
                    self.assertEqual(session.world["version"], before)
                    self.invoke(session, "instantiate_geometry_asset", base_version=before,
                                asset_ref=result["asset_ref"], entity_id="sweep", translation_m=[2, 0, 0])
            with closing(Session(read_json(EMPTY_WORLD), db_path=db)) as reopened:
                sweep = {"entity_id": "sweep", "part_id": "extrusion", "asset_ref": result["asset_ref"]}
                with patch.object(reopened._store, "surface_bytes", side_effect=AssertionError("source read")):
                    measured = self.invoke(reopened, "geometry-measure-cells", selection=sweep)
                    self.assertEqual(measured["volume_interval_m3"], [.75**2 * .5] * 2)
                    bounds = self.invoke(reopened, "query_entity_bounds", entity_id="sweep")
                    self.assertIsNone(bounds["source_geometry_bounds_local_m"])
                    aligned = self.invoke(reopened, "geometry-align-cells", moving=sweep, fixed=region, axis="x")
                    self.assertEqual(aligned["translation_interval_m"], [-2., -2.])
                    base = reopened.world["version"]
                    clear = self.invoke(reopened, "geometry-measure-cell-clearance", moving=sweep, fixed=region)
                    self.assertEqual(clear["distance_interval_m"], [1.25, 1.25])
                    self.invoke(reopened, "translate", base_version=base, ids=["sweep"], unit="m", delta=[-2, 0, 0])
                    check = self.invoke(reopened, "geometry-align-cells", moving=sweep, fixed=region, axis="x")
                    self.assertEqual(check["translation_interval_m"], [0, 0])
                    old = self.invoke(reopened, "geometry-align-cells", moving=sweep, fixed=region,
                                      axis="x", step=aligned["step"], branch=aligned["branch"])
                    self.assertEqual(old["translation_interval_m"], [-2, -2])
                    mismatch = reopened.invoke("geometry-measure-cells", {"selection": {**region, "entity_id": "sweep"}})
                    self.assertEqual(mismatch["status"], "failed")

    def test_unfinished_walk_and_empty_selection_do_not_fabricate_material(self):
        with closing(Session(read_json(EMPTY_WORLD))) as session:
            plate = self.invoke(session, "geometry-create-plate", width_m=1, depth_m=1,
                                thickness_m=1, voxel_size_m=.125)
            self.invoke(session, "instantiate_geometry_asset", base_version=0, asset_ref=plate["asset_ref"],
                        entity_id="plate", translation_m=[0, 0, 0])
            root = {"entity_id": "plate", "part_id": "plate"}
            result = self.invoke(session, "geometry-measure-cells", selection=root, max_nodes=1)
            self.assertFalse(result["traversal"]["complete"])
            self.assertTrue(result["remaining_regions"])
            self.assertIsNone(result["support_intervals_m"])
            self.assertEqual(result["volume_interval_m3"], [0, 1])
            self.assertEqual(self.invoke(session, "geometry-measure-cells",
                                         selection={**root, "regions": []})["volume_interval_m3"], [0, 0])
            version, revision = session.world["version"], session.revision
            failed = session.invoke("geometry-extrude-cells", {"selection": root, "axis": "z", "start_m": 0,
                                    "end_m": 1, "max_nodes": 1}, expected_revision=revision)
            self.assertEqual(failed["status"], "failed")
            self.assertEqual((session.world["version"], session.revision), (version, revision))

    def test_repeated_complete_measurement_reuses_immutable_cell_walk(self):
        with closing(Session(read_json(EMPTY_WORLD))) as session:
            plate = self.invoke(session, "geometry-create-plate", width_m=1, depth_m=1,
                                thickness_m=1, voxel_size_m=.125)
            self.invoke(session, "instantiate_geometry_asset", base_version=0, asset_ref=plate["asset_ref"],
                        entity_id="plate", translation_m=[0, 0, 0])
            selection = {"entity_id": "plate", "part_id": "plate"}
            query = {"selection": selection, "max_nodes": 65536}
            published = []
            first = session.invoke("geometry-measure-cells", query, progress=published.append)["result"]
            expected_events = deepcopy(first["operation_trace"]["events"])
            self.assertEqual([event for batch in published for event in batch["batch"]], expected_events)
            first["operation_trace"]["events"][0]["action"] = "caller_mutation"
            published.clear()
            repeated = session.invoke("geometry-measure-cells", query, progress=published.append)["result"]

            self.assertEqual(published, [])
            self.assertEqual(repeated["volume_interval_m3"], first["volume_interval_m3"])
            self.assertEqual(repeated["projection"], first["projection"])
            self.assertEqual(repeated["traversal"], first["traversal"])
            self.assertEqual(repeated["operation_trace"]["events"], expected_events)
            self.assertEqual(repeated["geometry_reads"]["cell_measurement_cache_hits"], 1)
            self.assertEqual(repeated["geometry_reads"]["indexed_node_lookups"], 0)
            repeated["operation_trace"]["events"][-1]["volume_total_m3"][0] = -1
            again = self.invoke(session, "geometry-measure-cells", **query)
            self.assertEqual(again["operation_trace"]["events"], expected_events)
            self.assertEqual(again["operation_trace"]["selected_count"], first["operation_trace"]["selected_count"])

    def test_section_only_prunes_and_matches_full_measurement(self):
        with closing(Session(read_json(EMPTY_WORLD))) as session:
            plate = self.invoke(session, "geometry-create-plate", width_m=1, depth_m=1,
                                thickness_m=1, voxel_size_m=.0625)
            self.invoke(session, "instantiate_geometry_asset", base_version=0, asset_ref=plate["asset_ref"],
                        entity_id="plate", translation_m=[2, 3, 4])
            root = {"entity_id": "plate", "part_id": "plate"}
            for axis, plane, selection in (("z", .5, root), ("x", 1, root), ("y", 5, root),
                                           ("y", .25, {**root, "regions": [{"depth": 1, "morton": 0}]})):
                args = {"selection": selection, "axis": axis, "slice_m": plane, "max_nodes": 65536}
                full = self.invoke(session, "geometry-measure-cells", **args)
                sliced = self.invoke(session, "geometry-measure-cells", **args, measure="section")
                self.assertEqual(sliced["section"], full["section"])
                self.assertTrue(sliced["traversal"]["complete"])
                self.assertLess(sliced["traversal"]["visited_nodes"], full["traversal"]["visited_nodes"])
                self.assertNotIn("projection", sliced)
                self.assertNotIn("volume_interval_m3", sliced)
                self.assertNotIn("support_intervals_m", sliced)
                self.assertEqual(sliced["geometry_reads"]["cell_measurement_cache_hits"], 0)
                if plane == 5:
                    self.assertEqual(sliced["traversal"]["node_reads"], 0)
                else:
                    self.assertEqual(sliced["operation_trace"]["events"][-1]["area_total_m2"],
                                     full["section"]["area_interval_m2"])
                    limited = self.invoke(session, "geometry-measure-cells", measure="section",
                                          **{**args, "max_nodes": 1})
                    self.assertFalse(limited["traversal"]["complete"])
                    lower, upper = limited["section"]["area_interval_m2"]
                    self.assertLessEqual(lower, full["section"]["area_interval_m2"][0])
                    self.assertGreaterEqual(upper, full["section"]["area_interval_m2"][1])

            invalid = session.invoke("geometry-measure-cells", {"selection": root, "measure": "section"})
            self.assertEqual(invalid["status"], "failed")

    def test_explicit_local_scope_rejects_whole_part_before_traversal(self):
        with closing(Session(read_json(EMPTY_WORLD))) as session:
            plate = self.invoke(session, "geometry-create-plate", width_m=1, depth_m=1,
                                thickness_m=1, voxel_size_m=.0625)
            self.invoke(session, "instantiate_geometry_asset", base_version=0, asset_ref=plate["asset_ref"],
                        entity_id="plate", translation_m=[0, 0, 0])
            root = {"entity_id": "plate", "part_id": "plate"}
            octants = [{"depth": 1, "morton": i} for i in range(8)]
            with patch("angrid.application.handlers.cell_tools._Selection.walk",
                       side_effect=AssertionError("unexpected occupancy traversal")):
                for tool, args in (
                        ("geometry-measure-cells", {"selection": root, "slice_m": .5}),
                        ("geometry-group-cells", {"selection": {**root, "regions": octants}}),
                        ("geometry-select-cells", {"selection": root, "depth": 4, "states": ["solid"],
                                                   "local_box_m": [[-1] * 3, [2] * 3]})):
                    blocked = session.invoke(tool, {**args, "scan_scope": "local"})
                    self.assertEqual(blocked["status"], "failed")
                    self.assertIn("whole part", blocked["error"])
                    self.assertIn("scan_scope", blocked["error"])
                    invalid = session.invoke(tool, {**args, "scan_scope": "arbitrary"})
                    self.assertIn("scan_scope", invalid["error"])
                    self.assertNotIn("unexpected occupancy traversal", invalid["error"])

            for scope in ("whole_volume", "whole_support", "whole_projection"):
                self.invoke(session, "geometry-measure-cells", selection=root, scan_scope=scope, max_nodes=1)
            self.invoke(session, "geometry-select-cells", selection=root, scan_scope="whole_cell_inventory",
                        depth=4, max_nodes=1)
            self.invoke(session, "geometry-group-cells", selection=root, scan_scope="whole_connectivity", max_nodes=1)
            self.invoke(session, "geometry-select-cells", selection=root, scan_scope="local", depth=3, max_nodes=1)
            self.invoke(session, "geometry-select-cells", selection=root, scan_scope="local", depth=4, slice_m=.5)
            self.invoke(session, "geometry-group-cells", selection=root, scan_scope="local", slice_m=.5)
            self.invoke(session, "geometry-measure-cells", selection=root, scan_scope="local",
                        measure="section", slice_m=.5)
            self.invoke(session, "geometry-measure-cells", selection={**root, "regions": octants[:1]},
                        scan_scope="local")

    def test_coarse_local_box_selection_refines_only_the_returned_region(self):
        with closing(Session(read_json(EMPTY_WORLD))) as session:
            plate = self.invoke(session, "geometry-create-plate", width_m=1, depth_m=1,
                                thickness_m=1, voxel_size_m=.125)
            self.invoke(session, "instantiate_geometry_asset", base_version=0, asset_ref=plate["asset_ref"],
                        entity_id="plate", translation_m=[0, 0, 0])
            tree = session._store.indexed_asset(plate["asset_ref"], session._lock,
                                                part_ids=["plate"])["parts"][0]["octree"]
            origin = tree["origin_m"]
            half = tree["root_size_m"] / 2
            coarse = self.invoke(session, "geometry-select-cells", selection={
                "entity_id": "plate", "part_id": "plate"}, local_box_m=[origin,
                [value + half for value in origin]], depth=1, max_nodes=64)
            self.assertEqual(coarse["selection"]["regions"], [{"depth": 1, "morton": 0}])
            self.assertEqual(coarse["selection_search"]["coverage"], "outward_cell_cover")

            full = self.invoke(session, "geometry-select-cells", selection={
                "entity_id": "plate", "part_id": "plate"}, depth=1, max_nodes=64)
            self.assertLess(coarse["traversal"]["visited_nodes"], full["traversal"]["visited_nodes"])

            refined = self.invoke(session, "geometry-select-cells", selection=coarse["selection"],
                                  depth=3, max_nodes=128)
            self.assertTrue(refined["traversal"]["complete"])
            self.assertTrue(refined["cells"])
            self.assertTrue(all(cell["morton"] >> (3 * (cell["depth"] - 1)) == 0
                                for cell in refined["cells"]))

    def test_local_measurement_intersects_selection_and_keys_cache_by_depth(self):
        with closing(Session(read_json(EMPTY_WORLD))) as session:
            plate = self.invoke(session, "geometry-create-plate", width_m=1, depth_m=1,
                                thickness_m=1, voxel_size_m=.0625)
            part = {"entity_id": "placed", "part_id": "plate", "asset_ref": plate["asset_ref"]}
            self.invoke(session, "instantiate_geometry_asset", base_version=0, entity_id=part["entity_id"],
                        asset_ref=part["asset_ref"], translation_m=[3, 1, 2])
            tree = session._store.indexed_asset(plate["asset_ref"], session._lock,
                                                part_ids=["plate"])["parts"][0]["octree"]
            origin = tree["origin_m"]
            box = [origin, [c + tree["root_size_m"] / 2 for c in origin]]
            local = {"local_box_m": box, "scan_scope": "local"}
            direct = self.invoke(session, "geometry-measure-cells", selection=part, depth=1, **local)
            self.assertEqual(direct["selection"]["regions"], [{"depth": 1, "morton": 0}])
            self.assertEqual(direct["selection_search"]["coverage"], "outward_cell_cover")
            self.assertEqual(direct["depth"], 1)
            self.assertGreater(direct["geometry_reads"]["indexed_node_lookups"], 0)
            selected = self.invoke(session, "geometry-select-cells", **part, depth=1, **local)
            reused = self.invoke(session, "geometry-measure-cells", selection=selected["selection"], depth=1,
                                 scan_scope="local")
            self.assertEqual(reused["volume_interval_m3"], direct["volume_interval_m3"])
            self.assertEqual(reused["geometry_reads"]["cell_measurement_cache_hits"], 1)
            fine = self.invoke(session, "geometry-measure-cells", **part, depth=4, **local)
            self.assertEqual(fine["geometry_reads"]["cell_measurement_cache_hits"], 0)
            self.assertGreater(fine["traversal"]["visited_nodes"], direct["traversal"]["visited_nodes"])
            self.assertLessEqual(direct["volume_interval_m3"][0], fine["volume_interval_m3"][0])
            self.assertGreaterEqual(direct["volume_interval_m3"][1], fine["volume_interval_m3"][1])
            plane = origin[2] + tree["root_size_m"] / 4
            sections = [self.invoke(session, "geometry-measure-cells", selection=part, measure="section",
                                    slice_m=plane, depth=d, **local) for d in (1, 4)]
            coarse_area, fine_area = [result["section"]["area_interval_m2"] for result in sections]
            self.assertEqual(coarse_area[0], 0)
            self.assertGreater(fine_area[0], 0)
            self.assertGreaterEqual(coarse_area[1], fine_area[1])

            empty = self.invoke(session, "geometry-measure-cells", **part, depth=4,
                                regions=[{"depth": 1, "morton": 7}], **local)
            self.assertEqual(empty["selection"]["regions"], [])
            self.assertEqual(empty["geometry_reads"]["indexed_node_lookups"], 0)
            bad = session.invoke("geometry-select-cells", {"selection": part, **part})
            self.assertEqual(bad["status"], "failed")
            stale = session.invoke("geometry-select-cells", {**part, "asset_ref": "stale"})
            self.assertIn("different geometry asset", stale["error"])
