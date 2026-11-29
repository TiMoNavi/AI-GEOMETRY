"""Bound the observations and verify snapshot-bound ROI proposals via the dispatcher."""

import unittest
from contextlib import closing
from unittest.mock import patch

from angrid.agent.jev_choice import JevUnavailable
from angrid.application.documents import EMPTY_WORLD
from angrid.application.handlers.cell_priority import _describe_region
from angrid.application.session import Session
from angrid.core.world import read_json
from angrid.transport.call_log import CallLog


TOOL = "geometry-prioritize-cell-regions"
PROVIDER = "angrid.agent.jev_choice.rank_candidates"


class CellPriorityTests(unittest.TestCase):
    def setUp(self):
        self.session = Session(read_json(EMPTY_WORLD))
        self.addCleanup(self.session.close)
        plate = self.call("geometry-create-plate", width_m=1, depth_m=1, thickness_m=1, voxel_size_m=.125)
        self.call("instantiate_geometry_asset", base_version=0, asset_ref=plate["asset_ref"],
                  entity_id="private-object", translation_m=[2, 3, 4])
        self.subject = {"entity_id": "private-object", "part_id": "plate", "asset_ref": plate["asset_ref"]}
        self.job = {"selection": self.subject, "goal": "A region containing a horizontal support surface.",
                    "region_budget": 2, "candidate_depth": 1}

    def call(self, name, **args):
        reply = self.session.invoke(name, args, expected_revision=self.session.revision)
        self.assertEqual(reply["status"], "ok", reply.get("error"))
        return reply["result"]

    def test_ranked_regions_keep_snapshot_anonymity_and_budget(self):
        self.call("translate", base_version=1, ids=["private-object"], delta=[10, 0, 0], unit="m")
        with patch(PROVIDER) as provider:
            def decide(goal, observations, *, limit, observation):
                self.assertEqual(goal, self.job["goal"])
                self.assertIn("World +Z", observation)
                self.assertEqual(limit, 2)
                for evidence in observations.values():
                    self.assertEqual(set(evidence), {"bounds_local_m", "cell_width_m", "state", "projection_pitch_m",
                                                     "projections"})
                return {"selected": ["C005", "C000"], "model": "test", "usage": {}, "elapsed_ms": 1}

            provider.side_effect = decide
            result = self.call(TOOL, **self.job, strategy="jev", branch="main", step=1)
        provider.assert_called_once()
        self.assertEqual(result["status"], "proposed")
        self.assertEqual(result["strategy_used"], "jev")
        self.assertEqual(result["translation_m"], [2, 3, 4])
        self.assertEqual(result["candidate_count"], 8)
        self.assertEqual(result["geometry_reads"]["indexed_node_lookups"], result["traversal"]["node_reads"])
        self.assertEqual(result["source_triangle_reads"], 0)
        trace = result["operation_trace"]
        self.assertEqual(trace["atoms"], [{"label": "粗查候选区域", "operation": TOOL, "start": 0,
                                         "count": len(trace["events"])}])
        self.assertEqual(trace["translation_m"], [2, 3, 4])
        local = self.call(TOOL, **self.job, strategy="local", branch="main", step=1)
        self.assertEqual(trace["events"], local["operation_trace"]["events"])
        regions = [result["candidates"][rid]["region"] for rid in ("C005", "C000")]
        self.assertEqual(result["selection"], {**self.subject, "regions": regions})
        domain = regions + result["deferred_selection"]["regions"]
        self.assertEqual(sorted((r["depth"], r["morton"]) for r in domain), [(1, m) for m in range(8)])
        followup = self.call("geometry-select-cells", branch=result["branch"], step=result["step"],
                             selection=result["selection"], depth=3)
        self.assertTrue(followup["traversal"]["complete"])
        self.assertEqual(followup["translation_m"], [2, 3, 4])

    def test_depth_zero_views_fallback_and_historical_budget(self):
        args = {**self.job, "observation_levels": 0}
        local = self.call(TOOL, **args, strategy="local")
        self.assertTrue(all("projections" not in c["evidence"] for c in local["candidates"].values()))
        self.assertLessEqual(local["traversal"]["visited_nodes"], 9)
        with patch(PROVIDER, side_effect=JevUnavailable("invalid_response")):
            result = self.call(TOOL, **args, strategy="jev")
        self.assertEqual(result["strategy_used"], "local")
        self.assertEqual(result["fallback_reason"], "invalid_response")
        self.assertEqual(result["selection"], local["selection"])
        self.assertEqual(result["deferred_selection"], local["deferred_selection"])

    def test_logged_coarse_walk_finishes_before_choice_and_keeps_the_decision(self):
        args = self.job
        with closing(CallLog(":memory:")) as journal:
            call = journal.start("doc", {"tool": TOOL, "args": args}, "mcp", "coarse-choice", None)

            def choose(goal, candidates, **options):
                live = journal.event_page("doc", call.row_id, 0, 512)
                self.assertGreater(len(live["events"]), 1)
                self.assertEqual(live["events"][0]["action"], "expand")
                return {"selected": list(candidates)[:2], "model": "test", "usage": {}, "elapsed_ms": 1}

            with patch(PROVIDER, side_effect=choose):
                reply = self.session.invoke(TOOL, args, progress=call.progress)
            self.assertEqual(reply["status"], "ok", reply)
            call.finish(reply, 200)
            item, = journal.page("doc", limit=1, order="asc")["calls"]
            receipt = item["visualization"]
            self.assertEqual(receipt["decision"]["strategy_requested"], "auto")
            self.assertEqual(receipt["decision"]["strategy_used"], "jev")
            self.assertEqual(receipt["decision"]["selected_ids"], reply["result"]["selected_ids"])
            events = journal.event_page("doc", call.row_id, 0, 512)
            self.assertEqual(events["total"], receipt["operation_trace"]["event_count"])

    def test_no_call_for_all_fit_empty_unread_or_oversized(self):
        with patch(PROVIDER, side_effect=AssertionError("unexpected provider dispatch")):
            all_fit = self.call(TOOL, **{**self.job, "region_budget": 8})
            self.assertEqual(all_fit["strategy_used"], "all")
            empty = self.call(TOOL, **{**self.job, "selection": {**self.subject, "regions": []}}, strategy="jev")
            self.assertEqual(empty["status"], "no_candidates")
            self.assertEqual(empty["selection"]["regions"], [])
            self.assertEqual(empty["traversal"]["node_reads"], 0)
            insufficient = self.call(TOOL, **self.job, max_nodes=1)
            self.assertEqual(insufficient["status"], "incomplete_observation")
            self.assertEqual(insufficient["traversal"]["visited_nodes"], 1)
            self.assertTrue(insufficient["remaining_regions"])
            self.assertEqual(insufficient["selection"]["regions"], [])
            self.assertFalse(insufficient["operation_trace"]["traversal_complete"])
            self.assertIn("defer", [e["action"] for e in insufficient["operation_trace"]["events"]])
            large = self.call(TOOL, **{**self.job, "candidate_depth": 3})
            self.assertEqual(large["status"], "candidate_limit")
            self.assertGreater(large["candidate_count"], large["candidate_limit"])
            self.assertEqual(large["deferred_selection"]["regions"], [{"depth": 0, "morton": 0}])

    def test_unknown_only_cells_are_deferred_without_spending_spare_probes(self):
        # Use the normal SQLite header and dispatcher. Supply leaf observations at
        # the node boundary to exercise different ratios of structure to unknown.
        evidence_states = ["unknown"] * 8

        def lookup(part, depth, morton, include_surface):
            return {"child_mask": 255} if depth == 0 else {"state": evidence_states[morton]}

        with patch.object(self.session._store, "_cached_node", side_effect=lookup), patch(PROVIDER) as provider:
            args = {**self.job, "observation_levels": 0}
            for strategy in ("local", "jev", "auto"):
                unresolved = self.call(TOOL, **args, strategy=strategy)
                self.assertEqual(unresolved["status"], "insufficient_evidence")
                self.assertEqual(unresolved["unknown_only_count"], 8)
                self.assertEqual(unresolved["eligible_candidate_count"], 0)
                self.assertEqual(unresolved["selection"]["regions"], [])
                self.assertEqual(len(unresolved["deferred_selection"]["regions"]), 8)
            all_fit = self.call(TOOL, **{**args, "region_budget": 8}, strategy="jev")
            self.assertEqual(all_fit["strategy_used"], "all")
            self.assertEqual(len(all_fit["selection"]["regions"]), 8)
            evidence_states[1] = "boundary"
            direct = self.call(TOOL, **args, strategy="jev")
            self.assertEqual(direct["strategy_used"], "all_eligible")
            self.assertEqual(direct["selection"]["regions"], [{"depth": 1, "morton": 1}])
            self.assertEqual(len(direct["deferred_selection"]["regions"]), 7)
            provider.assert_not_called()

            evidence_states[2:4] = ["boundary", "solid"]
            def inspect(goal, observations, *, limit, observation):
                self.assertEqual(len(observations), 3)
                self.assertTrue(all(o["state"] in {"boundary", "solid"} for o in observations.values()))
                return {"selected": list(observations)[:limit], "model": "test", "usage": {}, "elapsed_ms": 1}

            provider.side_effect = inspect
            for strategy in ("local", "jev"):
                ranked = self.call(TOOL, **args, strategy=strategy)
                self.assertEqual(ranked["eligible_candidate_count"], 3)
                self.assertEqual(ranked["unknown_only_count"], 5)
                self.assertTrue(all(ranked["candidates"][rid]["has_structure_evidence"] for rid in ranked["selected_ids"]))
                self.assertEqual(len(ranked["deferred_selection"]["regions"]), 6)
            provider.assert_called_once()

    def test_auto_without_credentials_uses_identical_local_order_without_network(self):
        with patch.dict("os.environ", {"FOXAPI_KEY": ""}), patch("angrid.agent.jev_choice._windows_api_key", return_value=""), \
                patch("angrid.agent.jev_choice.build_opener", side_effect=AssertionError("unexpected network access")):
            result = self.call(TOOL, **self.job)
        local = self.call(TOOL, **self.job, strategy="local")
        self.assertEqual((result["strategy_requested"], result["strategy_used"], result["fallback_reason"]),
                         ("auto", "local", "not_configured"))
        self.assertEqual(result["selection"], local["selection"])
        self.assertEqual(result["deferred_selection"], local["deferred_selection"])

    def test_projection_directions_and_coarse_boundary_coverage(self):
        tree = {"root_size_m": 2., "origin_m": [2., 3., 4.]}
        cells = [{"depth": 2, "morton": 1, "state": "boundary", "evidence_depth": 2},
                 {"depth": 1, "morton": 3, "state": "boundary", "evidence_depth": 1},
                 {"depth": 2, "morton": 32, "state": "unknown", "evidence_depth": 2}]
        evidence, _ = _describe_region(tree, (0, 0), cells, 2)
        self.assertEqual(evidence["projections"]["xy"], ["..::", "..::", "....", "?~.."])
        self.assertEqual(evidence["projections"]["xz"], ["....", "?...", "..::", ".~::"])
        self.assertEqual(evidence["projection_pitch_m"], .5)

