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
            first = self.invoke(session, "geometry-measure-cells", selection=selection, max_nodes=65536)
            expected_events = deepcopy(first["operation_trace"]["events"])
            first["operation_trace"]["events"][0]["action"] = "caller_mutation"
            repeated = self.invoke(session, "geometry-measure-cells", selection=selection, max_nodes=65536)

            self.assertEqual(repeated["volume_interval_m3"], first["volume_interval_m3"])
            self.assertEqual(repeated["projection"], first["projection"])
            self.assertEqual(repeated["traversal"], first["traversal"])
            self.assertEqual(repeated["operation_trace"]["events"], expected_events)
            self.assertEqual(repeated["geometry_reads"]["cell_measurement_cache_hits"], 1)
            self.assertEqual(repeated["geometry_reads"]["indexed_node_lookups"], 0)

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
