from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from angrid.transport.call_log import CallLog, summary, visualization_receipt
from tests.test_documents import call, request, serve


class ExecutionJournalTests(unittest.TestCase):
    def test_spatial_batch_scopes_survive_journal_and_model_compaction(self):
        from angrid.agent.project_evidence import collect_project_evidence, model_evidence
        from angrid.application.documents import Documents
        from angrid.application.session import Session
        from angrid.core.world import new_world
        from angrid.geometry.assets.native_geometry import generate_plate_asset

        with closing(Session(new_world())) as session, closing(Documents(session, None)) as documents, \
                closing(CallLog(":memory:")) as journal:
            asset = generate_plate_asset(width_m=.5, depth_m=.5, thickness_m=.5, voxel_size_m=.25)
            ref = asset["asset_ref"]
            with session.locked_store() as store:
                store.put_asset(ref, asset)
            ops = ([{"op": "select-dag", "max_nodes": 2}] * 6
                   + [{"op": "rank-points", "points": [[0, 0, 0], [1, 1, 1], [2, 2, 2]],
                       "threshold_m": 0, "limit": 1, "resolution": 3},
                      {"op": "dual-contour", "resolution": 3}]
                   + [{"op": "dag-stats"}] * 10)
            args = {"asset_ref": ref, "part_id": "plate", "operations": ops}
            tool = "geometry-query-spatial"
            run = journal.start("default", {"tool": tool, "args": args}, "mcp", "trace", None)
            response = session.invoke(tool, args)
            self.assertEqual(response["status"], "ok", response.get("error"))
            run.finish(response, 200)
            self.assertNotIn("operation_scopes", response["result"])
            evidence = collect_project_evidence(documents, journal, "default", ["trace"])
            saved = model_evidence(evidence)["records"][f"call:{run.row_id}"]["result"]
            self.assertEqual(saved["operation_count"], len(ops))
            self.assertEqual(saved["omitted_operation_scopes"], 2)
            scopes = saved["operation_scopes"]
            self.assertFalse(scopes["0"]["complete"])
            self.assertGreater(scopes["0"]["pending_regions"], 0)
            rank = scopes["6"]
            self.assertEqual((rank["verified_candidates"], rank["candidate_count"], rank["complete"]), (1, 3, False))
            self.assertEqual(scopes["7"]["geometry_basis"], "approximate_dual_contour")
            self.assertFalse(scopes["7"]["topology_certified"])

    def test_query_selections_preserve_input_and_returned_addresses_beyond_the_preview(self):
        ref = {"entity_id": "item", "part_id": "part", "asset_ref": "asset"}
        requested = [{"depth": 3, "morton": m} for m in (30, 11, 15, 3, 2, 7, 44, 44)]
        returned = [{"depth": 3, "morton": m} for m in range(80, 89)]
        cells = [{**row, "evidence_depth": 3, "evidence_morton": row["morton"]} for row in returned]
        cells[-4].update(evidence_depth=2, evidence_morton=10)
        cells[-3].update(evidence_depth=2, evidence_morton=11)  # Different parent.
        cells[-2]["morton"] = 21  # Does not describe this selected address.
        cells[-1].pop("evidence_morton")
        with closing(CallLog(":memory:")) as log:
            run = log.start("doc", {"tool": "geometry-select-cells", "args": {
                "selection": {**ref, "regions": requested}}}, "mcp", None, None)
            response = {"status": "ok", "result": {"selection": {**ref, "regions": returned}, "cells": cells}}
            self.assertEqual(run.finish(response, 200), response)
            saved, = log.page("doc", order="asc", limit=1)["calls"]
            self.assertEqual(saved["args"]["selection"]["regions"][-1], {"omitted_items": 2})
            self.assertEqual(saved["result"]["selection"]["regions"][-1], {"omitted_items": 3})
            inputs, outputs = saved["visualization"]["cell_selections"]
            self.assertEqual(inputs, {**ref, "source": "request", "path": "selection", "total": 8,
                                      "omitted_count": 0, "addresses": [[3, row["morton"]] for row in requested]})
            self.assertEqual(outputs, {**ref, "source": "result", "path": "selection", "total": 9, "omitted_count": 0,
                                       "addresses": [[3, m, 3, m] for m in range(80, 85)]
                                       + [[3, 85, 2, 10], [3, 86, None, None], [3, 87, None, None], [3, 88, None, None]]})
            del saved["visualization"]
            log.db.execute("UPDATE calls SET body=? WHERE id=?", (json.dumps(saved), run.row_id))
            old, = log.page("doc", order="asc", limit=1)["calls"]
            self.assertNotIn("cell_selections", old["visualization"])

    def test_query_selections_use_schema_roles_and_share_a_bounded_address_budget(self):
        from angrid.transport.review_selection import MAX_SELECTION_ADDRESSES

        ref = {"entity_id": "item", "part_id": "part"}
        limit = MAX_SELECTION_ADDRESSES
        large = {**ref, "regions": [{"depth": 5, "morton": i} for i in range(limit + 2)]}
        small = {**ref, "regions": [{"depth": 0, "morton": 0}]}
        empty = {**ref, "regions": []}
        with closing(CallLog(":memory:")) as log:
            def groups(tool, args, result=None, ok=True):
                run = log.start("doc", {"tool": tool, "args": args}, "mcp", None, None)
                run.finish({"status": "ok" if ok else "failed", "result": result}, 200 if ok else 400)
                return run.record["visualization"].get("cell_selections", [])

            records = groups("motion-check-cell-rotation", {"moving": [ref, small], "obstacles": [large, empty, small]})
            self.assertEqual([(r["path"], len(r["addresses"]), r["omitted_count"]) for r in records],
                             [("moving.1", 1, 0), ("obstacles.0", limit - 1, 3), ("obstacles.1", 0, 0),
                              ("obstacles.2", 0, 1)])
            inputs, outputs = groups("geometry-select-cells", large, {"selection": large})
            self.assertEqual([len(g["addresses"]) for g in (inputs, outputs)], [limit, limit])
            self.assertEqual(outputs["addresses"][-1], [5, limit - 1, None, None])
            self.assertEqual([g["omitted_count"] for g in (inputs, outputs)], [2, 2])
            self.assertEqual(groups("geometry-select-cells", ref, {"ascii_slice": {}}), [])
            returned_empty, = groups("geometry-select-cells", ref, {"selection": empty, "cells": []})
            self.assertEqual((returned_empty["source"], returned_empty["addresses"]), ("result", []))
            self.assertEqual(groups("geometry-measure-cells", ref, {"selection": large}), [])
            self.assertEqual(groups("geometry-select-cells", small, ok=False), [])
            self.assertEqual(groups("geometry-observe-cells", {"arbitrary": small}), [])

    def test_legacy_component_page_is_reconstructed_only_when_its_retained_faces_match(self):
        from tests.test_geometry_components import imported_mesh
        import trimesh

        mesh = trimesh.creation.box()
        asset, source, part = imported_mesh(mesh.vertices, mesh.faces)
        with TemporaryDirectory() as temp, serve(Path(temp) / "workspace.db") as server:
            with server.documents.use("default") as session, session.locked_store() as store:
                store.put_asset(asset["asset_ref"], asset)
                store.put_geometry_blob(asset["source_blob_ref"], source)
            args = {"asset_ref": asset["asset_ref"], "part_id": part, "component_id": f"{part}:component:0",
                    "face_offset": 2, "face_limit": 8, "include_triangles": True}
            original = call(server, "default", "analyze_geometry_components", args)["result"]["selected_component"]
            journal = server.calls
            row_id, body = journal.db.execute("SELECT id,body FROM calls").fetchone()
            legacy = json.loads(body)
            del legacy["visualization"]
            legacy["result"].pop("next_face_call", None)
            journal.db.execute("UPDATE calls SET body=? WHERE id=?", (json.dumps(legacy), row_id))
            path = f"/api/documents/default/calls/{row_id}/asset-page"
            status, response = request(server, "GET", path)
            self.assertEqual(status, 200, response)
            page = response["asset_geometry"]
            self.assertEqual(page["triangles"], original["triangles_m"])
            self.assertEqual(page["page"], {"offset": 2, "count": 8, "total": 12})
            self.assertEqual(page["next_face_offset"], 10)
            self.assertEqual((page["retained_triangle_count"], page["triangle_source"]), (6, "verified_asset_page"))
            self.assertEqual(journal.db.execute("SELECT count(*) FROM calls").fetchone()[0], 1)
            legacy["result"]["selected_component"]["face_ids"][0] += 1
            journal.db.execute("UPDATE calls SET body=? WHERE id=?", (json.dumps(legacy), row_id))
            self.assertEqual(request(server, "GET", path)[0], 409)
            self.assertEqual(request(server, "GET", path.replace(f"/{row_id}/", "/9999/"))[0], 404)

    def test_asset_local_face_page_survives_compaction_without_a_scene_entity(self):
        box = {"min": [1, 2, 3], "max": [2, 3, 3]}
        triangle = [[1, 2, 3], [2, 2, 3], [1, 3, 3]]
        selected = {"component_id": "part:component:4", "bounds_m": box, "face_count": 512,
                    "face_offset": 256, "next_face_offset": None, "coordinate_space": "asset_local",
                    "triangles_m": [triangle] * 256}
        result = {"asset_ref": "asset1", "part_id": "part", "selected_component": selected}
        with TemporaryDirectory() as temp, closing(CallLog(Path(temp) / "log.db")) as log:
            run = log.start("doc", {"tool": "source_reader", "args": {}}, "mcp", None, None)
            run.finish({"status": "ok", "result": result}, 200)
            saved, = log.page("doc", order="asc", limit=1)["calls"]
            v = saved["visualization"]
            self.assertEqual(v["targets"], [])
            self.assertEqual(v["asset_geometry"]["triangles"], [triangle] * 256)
            self.assertEqual(v["asset_geometry"]["bounds"], [box])
            self.assertEqual(v["asset_geometry"]["page"], {"offset": 256, "count": 256, "total": 512})
            del v["asset_geometry"]["next_face_offset"]
            del v["evidence_summary"]
            log.db.execute("UPDATE calls SET body=? WHERE id=?", (json.dumps(saved), run.row_id))
            upgraded, = log.page("doc", order="asc", limit=1)["calls"]
            self.assertEqual(upgraded["visualization"]["asset_geometry"]["triangles"], [triangle] * 256)
            self.assertIsNone(upgraded["visualization"]["asset_geometry"]["next_face_offset"])
            self.assertIn("已到该分量页尾", upgraded["visualization"]["evidence_summary"])
            del saved["visualization"]
            log.db.execute("UPDATE calls SET body=? WHERE id=?", (json.dumps(saved), run.row_id))
            old, = log.page("doc", order="asc", limit=1)["calls"]
            old_v = old["visualization"]
            self.assertEqual(old_v["asset_geometry"]["triangles"], [triangle] * 6)
            self.assertEqual(old_v["asset_geometry"]["page"], v["asset_geometry"]["page"])
            self.assertIn("257–512", old_v["result_summary"])
            self.assertIn("留存 6", old_v["evidence_summary"])
            self.assertIn("已到该分量页尾", old_v["evidence_summary"])
            self.assertIsNone(old_v["asset_geometry"]["next_face_offset"])
        for invalid in [dict(selected, coordinate_space="world"), dict(selected, face_offset=513)]:
            self.assertNotIn("asset_geometry", visualization_receipt(
                "source_reader", {}, dict(result, selected_component=invalid), {}))

    def test_candidate_choices_survive_preview_truncation_and_old_calls_are_honest(self):
        selection = {"entity_id": "fixture", "part_id": "part"}
        geometry = {"state": "mixed", "bounds_local_m": [[0, 0, 0], [1, 1, 1]],
                    "projections": {"xy": ["~.", ".+"], "yz": ["?.", ".#"], "xz": ["..", "~~"]}}
        result = {"branch": "main", "step": 2, "selection": selection,
                  "candidate_count": 40, "region_budget": 2, "strategy_requested": "jev",
                  "strategy_used": "local", "fallback_reason": "timeout", "rotation_axes": [1, 2, 3],
                  "translation_m": [2, 3, 4], "selected_ids": ["C039", "C004"],
                  "candidates": {f"C{i:03d}": {"region": {"depth": 2, "morton": i},
                                              "evidence": geometry, "has_structure_evidence": True}
                                 for i in range(40)}}
        with TemporaryDirectory() as temp, closing(CallLog(Path(temp) / "log.db")) as journal:
            run = journal.start("doc", {"tool": "another_read_tool", "args": {"goal": "inspect an edge"}},
                                "mcp", "decision-test", None)
            run.finish({"status": "ok", "result": result}, 200)
            saved, = journal.page("doc", order="asc", limit=1)["calls"]
            decision = saved["visualization"]["decision"]
            self.assertEqual(decision["selected_ids"], ["C039", "C004"])
            self.assertEqual(len(decision["candidates"]), 40)
            self.assertNotIn("partial", decision)
            self.assertEqual((decision["goal"], decision["strategy_used"], decision["fallback_reason"]),
                             ("inspect an edge", "local", "timeout"))
            last = decision["candidates"][-1]
            self.assertEqual(last["target"]["morton"], 39)
            self.assertEqual(last["target"]["world_pose"]["translation"], [2, 3, 4])
            self.assertEqual(last["projections"], geometry["projections"])
            self.assertNotIn("C039", saved["result"]["candidates"])

            del saved["visualization"]["decision"]
            journal.db.execute("UPDATE calls SET body=? WHERE id=?", (json.dumps(saved), run.row_id))
            old, = journal.page("doc", order="asc", limit=1)["calls"]
            partial = old["visualization"]["decision"]
            self.assertTrue(partial["partial"])
            self.assertEqual(partial["selected_ids"], ["C039", "C004"])
            self.assertNotIn("C039", [entry["id"] for entry in partial["candidates"]])

    def test_followup_options_record_a_proposed_action_and_only_for_completed_calls(self):
        result = {"followup": {"selected_action": "inspect_plane", "available_actions": ["inspect_plane", "survey"],
                               "next_call": {"name": "measure_section", "arguments": {"step": 2}},
                               "observation_purpose": "Inspect the shared height.",
                               "status": "proposed", "strategy_used": "jev"}}
        decision = visualization_receipt("another_tool", {}, result, {})["decision"]
        self.assertEqual(decision, {"kind": "actions", "candidate_count": 2, "candidates": [
            {"id": "inspect_plane", "description": "Inspect the shared height."}, {"id": "survey"}], "selected_ids": ["inspect_plane"],
            "next_tool": "measure_section", "status": "proposed", "strategy_used": "jev"})
        self.assertNotIn("decision", visualization_receipt("another_tool", {}, result, {}, running=True))
        self.assertNotIn("decision", visualization_receipt("another_tool", {}, result, {}, failed=True))
        compact = {"selected_action": "inspect_plane", "available_actions": {"omitted_items": 2}}
        partial = visualization_receipt("another_tool", {}, compact, {})["decision"]
        self.assertEqual(partial["selected_ids"], ["inspect_plane"])
        self.assertTrue(partial["partial"])
        self.assertNotIn("candidate_count", partial)

    def test_running_call_persists_latest_structured_operation_progress(self):
        with TemporaryDirectory() as temp:
            with closing(CallLog(Path(temp) / "calls.sqlite3")) as journal:
                run = journal.start("default", {"tool": "geometry-select-cells"}, "mcp", "turn-1", None)
                run.progress({"metadata": {"operation": "geometry-select-cells"}, "event_count": 24,
                              "event": {"action": "visit", "depth": 3, "morton": 128}, "batch": []})
                item, = journal.page("default", limit=10, order="asc", row_id=run.row_id)["calls"]
                self.assertEqual(item["status"], "running")
                self.assertEqual(item["progress"]["event_count"], 24)
                progress_event = item["progress"]["event"]
                self.assertEqual((progress_event["action"], progress_event["depth"], progress_event["morton"]),
                                 ("visit", 3, 128))

    def test_streamed_operation_events_are_available_during_execution_and_not_duplicated_at_finish(self):
        event = {"action": "measure", "targets": [{"role": "moving", "depth": 1, "morton": 0}]}
        metadata = {"operation": "geometry-measure-cell-clearance", "targets": [
            {"entity_id": "chair", "part_id": "seat", "role": "moving",
             "tree": {"origin_m": [0, 0, 0], "root_size_m": 1},
             "world_pose": {"translation": [0, 0, 0], "axes": [1, 2, 3]}}]}
        with TemporaryDirectory() as temp:
            with closing(CallLog(Path(temp) / "calls.sqlite3")) as journal:
                run = journal.start("default", {"tool": "geometry-measure-cell-clearance"}, "mcp", "turn-1", None)
                run.progress({"metadata": metadata, "event_count": 1, "event": event, "batch": [event]})
                live = journal.event_page("default", run.row_id, 0, 10)
                self.assertEqual(live["total"], 1)
                self.assertEqual(live["events"][0]["targets"][0]["entity_id"], "chair")
                trace = {"traversal_complete": True, "capture_complete": True, "selected_count": 0,
                         "events": [event], "entity_id": "chair", "part_id": "seat"}
                run.finish({"status": "ok", "result": {"operation_trace": trace}}, 200)
                saved = journal.event_page("default", run.row_id, 0, 10)
                self.assertEqual(saved["total"], 1)
                self.assertEqual(len(saved["events"]), 1)

    def test_event_keyframes_index_real_decisions_across_stream_and_final_suffix(self):
        evidence = {"segments": [[[0, 0, 0], [1, 0, 0]]]}
        def measure(upper, unit=None, witness=True):
            return {"action": "measure", "upper_witness_m": upper, "distance_unit": unit,
                    "evidence": evidence if witness else {}}

        events = [
            {"action": "visit", "depth": 0}, {"action": "expand", "reason": "clip_to_requested_regions"},
            {"action": "expand", "reason": "stored_children"}, measure(2), measure(10, "m"),
            measure(7, "m", False), {"action": "prune", "pruned_pairs": 1},
            {"action": "prune", "pruned_pairs": 5}, measure(9, "m"), measure(6, "m"),
            {"action": "prune", "pruned_pairs": 7}, {"action": "visit", "targets": [{"depth": 3}]},
            {"action": "stop"},
        ]
        with closing(CallLog(":memory:")) as journal:
            run = journal.start("default", {"tool": "test-search"}, "mcp", None, None)
            for start, end in [(0, 5), (5, 9)]:
                run.progress({"metadata": {}, "event_count": end, "event": events[end - 1], "batch": events[start:end]})
            live, = journal.page("default", limit=1, order="asc")["calls"]
            self.assertEqual(live["event_keyframes"], {"clip": 1, "expand": 2, "measure": 3, "witness": 3,
                             "prune": 6, "bulk_prune": 7, "improved_witness": 8})
            run.finish({"status": "ok", "result": {"operation_trace": {"traversal_complete": True, "events": events}}}, 200)
            saved, = journal.page("default", limit=1, order="asc")["calls"]
            self.assertEqual(saved["event_keyframes"], {**live["event_keyframes"], "improved_witness": 9,
                             "deepest": 11, "stop": 12})
            self.assertEqual(len(journal.event_page("default", run.row_id, 0, 25)["events"]), len(events))

    def test_event_keyframes_recover_with_failed_stream_batch(self):
        events = [{"action": "select"}, {"action": "prune"}]
        with closing(CallLog(":memory:")) as journal:
            run = journal.start("default", {"tool": "test-search"}, "mcp", None, None)
            journal.db.execute("""CREATE TRIGGER fail_chunk BEFORE INSERT ON call_event_chunks
                BEGIN SELECT RAISE(ABORT, 'test interrupted write'); END""")
            with self.assertLogs(level="ERROR"):
                run.progress({"metadata": {}, "event_count": 1, "event": events[0], "batch": events[:1]})
            self.assertEqual(run.record["event_keyframes"], {})
            self.assertIsNone(journal.event_page("default", run.row_id, 0, 2))
            journal.db.execute("DROP TRIGGER fail_chunk")
            run.finish({"status": "ok", "result": {"operation_trace": {"traversal_complete": True, "events": events}}}, 200)
            saved, = journal.page("default", limit=1, order="asc")["calls"]
            self.assertEqual(saved["event_keyframes"], {"select": 0, "prune": 1})
            self.assertEqual(saved["progress_lost_events"], 0)
            self.assertEqual(journal.event_page("default", run.row_id, 0, 2)["events"], events)

    def test_live_event_pages_expand_shared_targets_and_publish_matching_snapshot(self):
        metadata = {"operation": "geometry-measure-cell-clearance", "branch": "branch-2", "step": 7,
                    "world_version": 9, "targets": [
                        {"entity_id": "chair", "part_id": "seat", "role": "moving",
                         "tree": {"origin_m": [1, 2, 3], "root_size_m": 2},
                         "world_pose": {"translation": [4, 5, 6], "axes": [1, 2, 3]}},
                        {"entity_id": "table", "part_id": "top", "role": "obstacle",
                         "tree": {"origin_m": [0, 0, 0], "root_size_m": 1},
                         "world_pose": {"translation": [0, 0, 0], "axes": [1, 2, 3]}}]}
        events = [{"action": "measure", "targets": [
            {"role": "moving", "depth": 2, "morton": 4, "state": "solid"},
            {"role": "obstacle", "depth": 1, "morton": 3, "state": "boundary"}],
            "lower_bound_m": .25, "evidence": {"segments": [[[1, 2, 3], [4, 5, 6]]]} }]
        with TemporaryDirectory() as temp:
            with closing(CallLog(Path(temp) / "calls.sqlite3")) as journal:
                run = journal.start("default", {"tool": "geometry-measure-cell-clearance"},
                                    "mcp", "turn-1", None)
                run.progress({"metadata": metadata, "event_count": 1, "event": events[0], "batch": events})
                row = journal.db.execute("SELECT events FROM call_event_chunks WHERE call_id=?",
                                         (run.row_id,)).fetchone()
                stored_event = __import__("json").loads(row[0])[0]
                self.assertNotIn("tree", stored_event["targets"][0])
                self.assertNotIn("world_pose", stored_event["targets"][0])
                live = journal.event_page("default", run.row_id, 0, 1)
                self.assertEqual(live["events"][0]["targets"][0]["entity_id"], "chair")
                self.assertEqual(live["events"][0]["targets"][1]["entity_id"], "table")
                self.assertEqual(live["events"][0]["targets"][0]["tree"], metadata["targets"][0]["tree"])
                item, = journal.page("default", limit=1, order="asc", row_id=run.row_id)["calls"]
                self.assertEqual(item["visualization"]["snapshot"],
                                 {"branch": "branch-2", "step": 7, "world_version": 9})
                self.assertEqual(item["progress_event_count"], live["total"])

    def test_successful_stream_only_operation_marks_missing_live_events_incomplete(self):
        metadata = {"operation": "geometry-measure-cell-clearance", "targets": []}
        with TemporaryDirectory() as temp:
            with closing(CallLog(Path(temp) / "calls.sqlite3")) as journal:
                run = journal.start("default", {"tool": "geometry-measure-cell-clearance"}, "mcp", None, None)
                run.progress({"metadata": metadata, "event_count": 1, "event": {"action": "visit"},
                              "batch": [{"action": "visit"}]})
                run.progress({"metadata": metadata, "event_count": 3, "event": {"action": "measure"},
                              "batch": [{"action": "measure"}]})
                run.finish({"status": "ok", "result": {"distance_interval_m": [.5, .7]}}, 200)
                item, = journal.page("default", limit=1, order="asc", row_id=run.row_id)["calls"]
                self.assertEqual(item["progress_event_count"], 1)
                self.assertEqual(item["progress_lost_events"], 2)
                self.assertFalse(item["progress"]["capture_complete"])
                page = journal.event_page("default", run.row_id, 0, 10)
                self.assertEqual((page["total"], len(page["events"])), (1, 1))

    def test_operation_event_pages_persist_without_bloating_tool_or_history_responses(self):
        events = [{"action": "select", "depth": 5, "morton": index} for index in range(4681)]
        trace = {"traversal_complete": True, "capture_complete": True, "selected_count": len(events),
                 "events": events, "entity_id": "plate", "part_id": "body"}
        envelope = {"status": "ok", "result": {"operation_trace": trace, "branch": "main", "step": 1}}
        with TemporaryDirectory() as temp:
            path = Path(temp) / "calls.sqlite3"
            with closing(CallLog(path)) as journal:
                run = journal.start("default", {"tool": "geometry-select-cells"}, "mcp", None, None)
                reply = run.finish(envelope, 200)
                row_id = run.row_id
                self.assertNotIn("events", reply["result"]["operation_trace"])
                self.assertIs(envelope["result"]["operation_trace"]["events"], events)
            with closing(CallLog(path)) as journal:
                item, = journal.page("default", limit=10, order="asc")["calls"]
                self.assertNotIn("operation_trace", item["result"])
                metadata = item["visualization"]["operation_trace"]
                self.assertNotIn("events", metadata)
                self.assertEqual((metadata["event_count"], metadata["call_id"]), (len(events), row_id))
                recorded = []
                offset = 0
                while offset is not None:
                    page = journal.event_page("default", row_id, offset, 197)
                    self.assertEqual((page["offset"], page["total"]), (len(recorded), len(events)))
                    recorded.extend(page["events"])
                    offset = page["next_offset"]
                self.assertEqual(recorded, events)
                self.assertIsNone(journal.event_page("another-document", row_id, 0, 10))
                self.assertEqual(journal.event_page("default", row_id, 9999, 10)["events"], [])

    def test_event_endpoint_distinguishes_empty_trace_from_unrecorded_call_and_rejects_invalid_pages(self):
        with TemporaryDirectory() as temp, serve(Path(temp) / "workspace.sqlite3") as server:
            normal = server.calls.start("default", {"tool": "state_read"}, "http", None, None)
            normal.finish({"status": "ok", "result": {}}, 200)
            self.assertEqual(request(server, "GET", f"/api/calls/{normal.row_id}/events")[0], 404)
            empty = server.calls.start("default", {"tool": "geometry-select-cells"}, "http", None, None)
            empty.finish({"status": "ok", "result": {"operation_trace": {
                "traversal_complete": True, "capture_complete": True, "selected_count": 0, "events": []}}}, 200)
            url = f"/api/documents/default/calls/{empty.row_id}/events"
            self.assertEqual(request(server, "GET", url), (200, {
                "events": [], "offset": 0, "total": 0, "next_offset": None}))
            other = request(server, "POST", "/api/documents", {"name": "另一工程"})[1]["document"]["id"]
            self.assertEqual(request(server, "GET", url.replace("/default/", f"/{other}/"))[0], 404)
            for query in ("offset=-1", "limit=0", "limit=513", "offset=0&offset=1", "test=1", "limit=a"):
                with self.subTest(query=query):
                    self.assertEqual(request(server, "GET", url + "?" + query)[0], 400)

    def test_failed_event_page_write_cannot_publish_partial_replay(self):
        with closing(CallLog(":memory:")) as journal:
            run = journal.start("default", {"tool": "geometry-select-cells"}, "mcp", None, None)
            journal.db.execute("""CREATE TRIGGER fail_second_chunk BEFORE INSERT ON call_event_chunks
                WHEN NEW.chunk = 1 BEGIN SELECT RAISE(ABORT, 'test interrupted write'); END""")
            trace = {"selected_count": 300, "traversal_complete": True, "events": [{"action": "select"}] * 300}
            with self.assertLogs(level="ERROR"), self.assertRaises(sqlite3.IntegrityError):
                run.finish({"status": "ok", "result": {"operation_trace": trace}}, 200)
            self.assertEqual(journal.db.execute("SELECT COUNT(*) FROM call_event_chunks").fetchone(), (0,))
            self.assertIsNone(journal.event_page("default", run.row_id, 0, 10))
            run.finish({"status": "failed", "error_code": "storage_error"}, 500)
            self.assertEqual([stage["name"] for stage in run.record["stages"]], ["received", "failed"])

    def test_rotation_receipt_preserves_pair_identity_interval_endpoints_and_clear_pairs(self):
        moving = [{"entity_id": "room-C", "part_id": part} for part in ("C011", "C012")]
        obstacle = [{"entity_id": "chair-position-2", "part_id": "C040"}]
        touching = {"start_deg": 20.9076, "end_deg": 77.1833,
                    "include_start": True, "include_end": True}
        overlap = {"start_deg": 20.9076, "end_deg": 77.1833,
                   "include_start": False, "include_end": False}
        result = {
            "branch": "branch-1", "step": 3, "world_version": 3, "complete": True,
            "first_contact_deg": 20.9076, "angle_range_deg": [0, 90],
            "pivot_m": [0.265, 0.51, 0.13], "axis": [0, 0, -1],
            "reference_angle_deg": 65,
            "contact_intervals_deg": [touching], "overlap_intervals_deg": [overlap],
            "unresolved_intervals_deg": [],
            "pairs": [
                {"moving": moving[0], "obstacle": obstacle[0], "complete": True,
                 "contact_intervals_deg": [touching], "overlap_intervals_deg": [overlap],
                 "unresolved_intervals_deg": []},
                {"moving": moving[1], "obstacle": obstacle[0], "complete": True,
                 "contact_intervals_deg": [], "overlap_intervals_deg": [],
                 "unresolved_intervals_deg": []},
            ],
        }
        receipt = visualization_receipt("motion-check-rotation",
            {"branch": "branch-1", "moving": moving, "obstacles": obstacle},
            result, {"branch": "branch-1", "head": 3, "world_version": 3}, call_id=649)

        self.assertEqual(receipt["snapshot"], {"branch": "branch-1", "step": 3, "world_version": 3})
        self.assertEqual(receipt["outcome"], "overlap")
        self.assertTrue(receipt["motion"]["complete"])
        self.assertTrue(receipt["motion"]["pair_coverage_complete"])
        self.assertEqual(receipt["motion"]["pairs"][0]["moving"], moving[0])
        self.assertEqual(receipt["motion"]["pairs"][0]["contact_intervals_deg"], [touching])
        self.assertEqual(receipt["motion"]["pairs"][0]["overlap_intervals_deg"], [overlap])
        self.assertEqual(receipt["motion"]["pairs"][1]["overlap_intervals_deg"], [])
        self.assertIn("C011 与 chair-position-2/C040 穿入 (20.9076°, 77.1833°)",
                      receipt["evidence_summary"])
        self.assertIn("C012 与 chair-position-2/C040 全程分离", receipt["evidence_summary"])

        clear = {**result, "first_contact_deg": None, "contact_intervals_deg": [],
                 "overlap_intervals_deg": [],
                 "pairs": [{**pair, "contact_intervals_deg": [], "overlap_intervals_deg": []}
                           for pair in result["pairs"]]}
        clear_receipt = visualization_receipt("motion-check-rotation",
            {"branch": "branch-1", "moving": moving, "obstacles": obstacle}, clear, {})
        self.assertEqual(clear_receipt["outcome"], "clear")
        self.assertTrue(clear_receipt["motion"]["complete"])

    def test_rotation_history_with_truncated_evidence_is_not_reported_as_clear(self):
        moving = [{"entity_id": "door", "part_id": "leaf"}]
        obstacles = [{"entity_id": "room", "part_id": "chair"}]
        result = {
            "complete": True, "angle_range_deg": [0, 90],
            "pivot_m": [0, 0, 0], "axis": [0, 0, 1], "reference_angle_deg": 45,
            "contact_intervals_deg": [], "overlap_intervals_deg": [{"omitted_items": 1}],
            "unresolved_intervals_deg": [],
            "pairs": [{"moving": moving[0], "obstacle": obstacles[0], "complete": True,
                       "contact_intervals_deg": [], "overlap_intervals_deg": [{"omitted_items": 1}],
                       "unresolved_intervals_deg": []}],
        }
        receipt = visualization_receipt("motion-check-rotation",
            {"moving": moving, "obstacles": obstacles}, result, {})

        self.assertEqual(receipt["outcome"], "unavailable")
        self.assertFalse(receipt["motion"]["complete"])
        self.assertFalse(receipt["motion"]["pairs"][0]["complete"])
        self.assertIn("历史摘要", receipt["evidence_summary"])

    def test_recursive_receipt_uses_resolved_morton_root_and_marks_budget_limit(self):
        result = {
            "branch": "branch-1", "step": 2, "entity_id": "chair", "part_id": "C040",
            "resolved_root": {"depth": 2, "morton": 14}, "requested": {"depth": 1, "morton": 3, "levels": 4},
            "target_depth": 5, "tree_max_depth": 7, "returned_nodes": 20, "node_reads": 12,
            "complete": False, "stop_reason": "node_budget_reached",
            "frontier": [{"depth": 5, "morton": 1200, "levels": 0}],
            "level_summary": [{"depth": 2, "size_m": 0.4, "counts": {"mixed": 1}}],
            "cells": [{"depth": 2, "morton": 14, "state": "mixed", "stored": True,
                       "origin_m": [1, 2, 3], "size_m": 0.4,
                       "bounds_m": {"min": [1, 2, 3], "max": [1.4, 2.4, 3.4]}}],
        }
        receipt = visualization_receipt("geometry-observe-cells",
            {"branch": "branch-1", "step": 2, "entity_id": "chair", "part_id": "C040",
             "depth": 1, "morton": 3},
            result, {})

        self.assertEqual(receipt["outcome"], "unresolved")
        self.assertEqual(receipt["recursion"]["resolved_root"], {"depth": 2, "morton": 14})
        self.assertEqual((receipt["targets"][0]["depth"], receipt["targets"][0]["morton"]), (2, 14))
        self.assertEqual(receipt["cells"][0]["morton"], 14)
        self.assertIn("起点 D2 / Morton 14", receipt["evidence_summary"])
        self.assertIn("仍有未决区域", receipt["evidence_summary"])

    def test_refinement_receipt_reads_report_from_edit_receipt(self):
        report = {"part_id": "C040", "coordinate_space": "asset_local",
                  "target_cell_size_m": 0.025, "max_boundary_cell_size_m": 0.1,
                  "visited_nodes": 35, "splits": 4, "met_surface_resolution": False,
                  "stop_reason": "child_test_budget",
                  "unresolved_boundary_leaves": [{"depth": 3, "morton": 312,
                                                    "reason": "child_test_budget"}],
                  "unknown_volume_leaves": []}
        receipt = visualization_receipt("geometry-refine-region", {
            "entity_id": "chair", "part_id": "C040", "region_m": [[1, 2, 0], [2, 3, 1]],
            "target_cell_size_m": 0.025,
        }, {"step": {"step": 5, "geometry_edit": report}},
            {"branch": "branch-1", "head": 5, "world_version": 5})

        self.assertEqual(receipt["outcome"], "unresolved")
        self.assertEqual(receipt["snapshot"]["step"], 5)
        self.assertEqual(receipt["recursion"]["splits"], 4)
        self.assertIn("仍有未决区域", receipt["evidence_summary"])

        failed = visualization_receipt("geometry-refine-region", {
            "entity_id": "chair", "part_id": "C040", "region_m": [[1, 2, 0], [2, 3, 1]],
            "target_cell_size_m": 0.025,
        }, {}, {"branch": "branch-1", "head": 5}, failed=True)
        self.assertEqual(failed["outcome"], "failed")

    def test_legacy_call_page_derives_verifiable_text_without_inventing_a_witness(self):
        with closing(CallLog(":memory:")) as journal:
            call = journal.start("default", {
                "tool": "query_entity_relation",
                "args": {"entity_a_id": "A", "part_a_id": "A001",
                         "entity_b_id": "B", "part_b_id": "A002"},
            }, "mcp", "legacy-relation", None)
            call.finish({"status": "ok", "result": {
                "solid_relation": "undetermined", "boundary_relation": "undetermined",
                "boundary_complete": False, "boundary_witness": None,
                "visited_pairs": 18, "candidate_pairs_checked": 9,
                "stop_reason": "node_budget_reached",
            }}, 200)
            row = journal.db.execute("SELECT body FROM calls WHERE id=?", (call.row_id,)).fetchone()
            record = __import__("json").loads(row[0])
            record.pop("visualization")
            journal.save(call.row_id, record)

            item, = journal.page("default", limit=1, order="asc")["calls"]

        self.assertEqual(item["visualization"]["result_summary"],
                         "实体关系 未确定 · 边界关系 未确定 · 边界判定未完成")
        self.assertIn("停止原因 达到节点搜索预算", item["visualization"]["evidence_summary"])
        self.assertNotIn("接触", item["visualization"]["result_summary"])
        self.assertNotIn("见证点", item["visualization"].get("evidence_summary", ""))

    def test_paired_search_keeps_counts_frontier_and_independent_witness_across_compaction(self):
        first = {"entity_id": "room", "part_id": "C040", "depth": 3, "morton": 273}
        second = {"entity_id": "room", "part_id": "C003", "cell": {"depth": 6, "morton": 2661}}
        result = {"visited_pairs": 2000, "candidate_pairs_checked": 2909, "triangle_pairs_tested": 60,
                  "remaining_pairs": 4131, "stop_reason": "node_budget_reached", "next_pair": [first, second],
                  "boundary_relation": "point", "boundary_witness": {"part_a_id": "C040", "face_a": 1,
                      "part_b_id": "C003", "face_b": 7, "points_m": [[1, 2, 3]]}}
        facts = ["已访问 2000 对节点", "检查候选三角面对 2909 次", "实测 60 对三角面", "停止原因 达到节点搜索预算",
                 "仍有 4131 对节点待查", "下一对待查区域 room/C040 D3 / Morton 273 与 room/C003 D6 / Morton 2661"]
        new = visualization_receipt("any_tool_with_search", {}, result, {})
        for fact in facts:
            self.assertEqual(new["evidence_summary"].count(fact), 1)
        with closing(CallLog(":memory:")) as journal:
            run = journal.start("doc", {"tool": "query_entity_relation"}, "mcp", None, None)
            run.finish({"status": "ok", "result": result}, 200)
            record, = journal.page("doc", order="asc", limit=1)["calls"]
            for fact in [*facts, "C040 面 1 与 C003 面 7", "见证点 (1, 2, 3) m"]:
                self.assertEqual(record["visualization"]["evidence_summary"].count(fact), 1)
            self.assertIn("边界关系 点", record["visualization"]["result_summary"])

            # Old receipts can retain facts missing from their compact result preview.
            del record["result"]["boundary_witness"], record["result"]["triangle_pairs_tested"]
            record["visualization"]["evidence_summary"] = (
                "C040 面 1 与 C003 面 7 · 见证点 (1, 2, 3) m · 检查候选节点对 2909 · "
                "测试三角面对 60 · 停止原因 node_budget_reached")
            journal.save(run.row_id, record)
            old, = journal.page("doc", order="asc", limit=1)["calls"]
            for fact in [*facts, "C040 面 1 与 C003 面 7", "见证点 (1, 2, 3) m"]:
                self.assertEqual(old["visualization"]["evidence_summary"].count(fact), 1)
            self.assertNotIn("检查候选节点对", old["visualization"]["evidence_summary"])

    def test_pair_search_does_not_promote_incomplete_addresses_or_counts(self):
        result = {"visited_pairs": 2000, "candidate_pairs_checked": 0, "triangle_pairs_tested": 0,
                  "remaining_pairs": False, "next_pair": [{"entity_id": "chair", "depth": 3, "morton": 280},
                                                          {"omitted_items": 4}]}
        receipt = visualization_receipt("any_tool_with_search", {}, result, {})
        self.assertEqual(receipt["evidence_summary"], "已访问 2000 对节点 · 检查候选三角面对 0 次 · 实测 0 对三角面")
        self.assertFalse(receipt.get("targets"))

    def test_latest_motion_reads_matching_snapshot_and_skips_browser_replays(self):
        members = [{"entity_id": "group", "part_id": f"part-{i}"} for i in range(10)]
        with TemporaryDirectory() as temp, serve(Path(temp) / "workspace.sqlite3") as server:
            journal = server.calls
            for branch, step, source, note, status in (
                ("main", 2, "mcp", "user sweep", "ok"),
                ("main", 2, "browser", "user sweep", "ok"),
                ("main", 2, "browser", "重放工作台转动查询 #1", "ok"),
                ("main", 3, "mcp", "", "ok"), ("other", 2, "mcp", "", "ok"),
                ("main", 2, "mcp", "", "failed"),
            ):
                event = journal.start("default", {"tool": "motion-check-rotation", "args": {"moving": members},
                                                   "source_message": note}, source, None, None)
                event.finish({"status": status, "result": {"branch": branch, "step": step}}, 200)
            code, data = request(server, "GET", "/api/calls?scene=rotation&branch=main&step=2")
            self.assertEqual(code, 200)
            item, = data["calls"]
            self.assertEqual((item["source"], item["source_message"]), ("browser", "user sweep"))
            self.assertEqual(item["args"]["moving"], members)
            self.assertEqual(request(server, "GET", "/api/calls?scene=rotation&branch=main&step=1")[1]["calls"], [])
    def test_large_surface_previews_retain_results_and_evidence(self):
        contours = [{"points_m": [[float(i)] * 3 for i in range(100)]} for _ in range(100)]
        section = {"contours": contours, "section_area_m2": 1., "stop_reason": "closed_contours",
                   "plane_normal": [0, 0, 1]}
        surface = {"covered_regions": contours, "samples": contours, "uncovered_area_m2": 2.,
                   "section": section, "offset_m": .125, "geometry_basis": "source_triangles"}
        with closing(CallLog(":memory:")) as journal:
            call = journal.start("default", {"tool": "geometry-find-section"}, "mcp", "inspect-1", None)
            call.finish({"status": "ok", "result": surface}, 200)
            record, = journal.page("default", limit=1, order="asc")["calls"]
        preview = record["result"]
        self.assertEqual(preview["uncovered_area_m2"], 2.)
        self.assertEqual(preview["section"]["section_area_m2"], 1.)
        self.assertEqual(preview["section"]["plane_normal"], [0, 0, 1])
        self.assertEqual(preview["section"]["stop_reason"], "closed_contours")
        self.assertEqual(preview["offset_m"], .125)
        self.assertEqual(record["trace_id"], "inspect-1")

    def test_split_readback_survives_journal_preview_budget(self):
        checks = {"positive": {"fully_retained_source_faces": 120, "max_retained_vertex_error_m": 0.0}}
        edit = {"positive": {"source_face_ids": list(range(140))}, "seam_contours_world_m": [],
                "stored_mesh_checks": checks}
        with closing(CallLog(":memory:")) as journal:
            call = journal.start("default", {"tool": "geometry-split-part"}, "mcp", "edit", None)
            call.finish({"status": "ok", "result": {"step": {"geometry_edit": edit}}}, 200)
            record, = journal.page("default", limit=1, order="asc")["calls"]
        self.assertEqual(record["result"]["stored_mesh_checks"], checks)

    def test_finding_keeps_all_receipt_links_after_detailed_measurements(self):
        links = [str(i) for i in range(1, 32)]
        finding = {"details": {str(i): list(range(20)) for i in range(50)}, "evidence_call_ids": links}
        with closing(CallLog(":memory:")) as journal:
            call = journal.start("default", {"tool": "project-save-finding"}, "mcp", "links", None)
            call.finish({"status": "ok", "result": finding}, 200)
            record, = journal.page("default", limit=1, order="asc")["calls"]
        self.assertEqual(record["result"]["evidence_call_ids"], links)

    def test_call_preview_persists_renderable_geometry_witnesses(self):
        result = {
            "boundary_witness": {"points_m": [[0, 0, 0], [1, 0, 0]]},
            "evidence": {"point_m": [0.5, 1, 0], "witness_points_m": [[2, 0, 0], [2, 1, 0]]},
            "nearest_point_world_m": [3, 0, 0],
            "plane_point_m": [10, 0, 0],
            "axis_u": [1, 0, 0],
            "axis_v": [0, 1, 0],
            "covered_regions": [{"exterior_uv_m": [[0, 0], [1, 0], [1, 1]],
                                 "holes_uv_m": [[[0.2, 0.2], [0.3, 0.2], [0.3, 0.3]]]}],
            "metric": "xy_projection_boundary_to_segment_distance",
            "witness": {"triangle_point_xy_m": [2, 3], "gate_point_xy_m": [4, 5]},
        }
        with closing(CallLog(":memory:")) as journal:
            call = journal.start("default", {"tool": "geometry-inspect"}, "mcp", "witness-1", None)
            call.finish({"status": "ok", "result": result}, 200)
            record, = journal.page("default", limit=1, order="asc")["calls"]

        self.assertEqual(record["result"]["review_geometry"], {
            "points": [[0.5, 1., 0.], [3., 0., 0.]],
            "segments": [[[0., 0., 0.], [1., 0., 0.]], [[2., 0., 0.], [2., 1., 0.]]],
            "polygons": [
                [[10., 0., 0.], [11., 0., 0.], [11., 1., 0.]],
                [[10.2, 0.2, 0.], [10.3, 0.2, 0.], [10.3, 0.3, 0.]],
            ],
            "xy_segments": [[[2, 3], [4, 5]]],
        })

    def test_review_geometry_bounds_vertex_payload_and_ignores_invalid_witnesses(self):
        oversized = [[float(i), 0., 0.] for i in range(8193)]
        result = {"evidence": {"points_m": oversized},
                  "boundary_witness": {"point_m": [0, 0, 0]},
                  "witness": {"point_m": [float("nan"), 0, 0]}}
        with closing(CallLog(":memory:")) as journal:
            call = journal.start("default", {"tool": "geometry-inspect"}, "mcp", "witness-2", None)
            call.finish({"status": "ok", "result": result}, 200)
            record, = journal.page("default", limit=1, order="asc")["calls"]

        geometry = record["result"]["review_geometry"]
        self.assertEqual(geometry["omitted_vertices"], 8193)
        self.assertEqual(geometry["points"], [[0., 0., 0.]])
        self.assertEqual(geometry["segments"], [])
        self.assertEqual(geometry["polygons"], [])
        self.assertEqual(geometry["xy_segments"], [])

    def test_receipt_keeps_real_cursor_and_task_survives_restart(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "workspace.sqlite3"
            endpoint = "/api/tools/call"
            headers = {"X-AnGrid-Client": "mcp", "X-AnGrid-Client-Id": "agent-one",
                       "X-AnGrid-Trace-Id": "task-17"}
            undo = {"tool": "history_undo", "args": {}, "expected_revision": 0, "call_id": "undo-one"}
            with serve(path) as server:
                original = request(server, "POST", endpoint, undo, headers)[1]
                self.assertEqual(original["state"]["head"], 2)
                redo = call(server, "default", "history_redo", expected_revision=1)
                self.assertEqual(redo["state"]["head"], 3)
                self.assertEqual(request(server, "POST", endpoint, undo, headers)[1], original)
                _, refused = request(server, "POST", endpoint, {**undo, "call_id": "new"}, headers)
                self.assertEqual(refused["error_code"], "revision_conflict")
                request(server, "POST", endpoint, {"tool": "state_read", "args": {}},
                        {"X-AnGrid-Client": "browser", "X-AnGrid-Background": "sync"})
                doc = request(server, "POST", "/api/documents", {"name": "separate"})[1]["document"]
                self.assertEqual(request(server, "GET", f"/api/documents/{doc['id']}/calls")[1]["calls"], [])
            with serve(path) as server:
                _, all_calls = request(server, "GET", "/api/calls")
                self.assertEqual(len(all_calls["calls"]), 4)
                _, page = request(server, "GET", "/api/calls?trace_id=task-17&limit=2&order=asc")
                first, retry = page["calls"]
                self.assertEqual((first["before"]["head"], first["after"]["head"]), (3, 2))
                self.assertEqual(first["source"], "mcp")
                self.assertEqual(first["client_id"], "agent-one")
                self.assertEqual([s["name"] for s in first["stages"]],
                                 ["received", "session", "dispatch", "committed", "reply"])
                self.assertEqual(retry["before"], retry["after"])
                self.assertEqual(retry["after"]["head"], 3)
                self.assertIn("receipt", [s["name"] for s in retry["stages"]])
                _, next_page = request(server, "GET", f"/api/calls?trace_id=task-17&order=asc&after={page['next_after']}")
                self.assertEqual([c["error_code"] for c in next_page["calls"]], ["revision_conflict"])
                _, exact = request(server, "GET", f"/api/calls?id={first['id']}")
                self.assertEqual(exact["calls"], [first])

    def test_portable_copy_starts_its_own_call_list(self):
        with TemporaryDirectory() as temp, serve(Path(temp) / "workspace.sqlite3") as server:
            call(server, "default", "state_read")
            _, raw = request(server, "GET", "/api/documents/default/file")
            _, imported = request(server, "POST", "/api/documents/import", raw)
            new_id = imported["document"]["id"]
            self.assertEqual(request(server, "GET", f"/api/documents/{new_id}/calls")[1]["calls"], [])
            self.assertEqual(len(request(server, "GET", "/api/calls")[1]["calls"]), 1)

    def test_restart_marks_missing_outcome_and_bounds_large_results(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "calls.sqlite3"
            with closing(CallLog(path)) as journal:
                pending = journal.start("default", {"tool": "example"}, "http", None, None)
                pending.stage("dispatch", handler="_example")
            with closing(CallLog(path)) as reopened:
                item, = reopened.page("default", limit=1, order="asc")["calls"]
                self.assertEqual((item["status"], item["error_code"]), ("failed", "execution_interrupted"))
                self.assertEqual(item["stages"][-1]["name"], "interrupted")
                self.assertIsNone(item["after"])
        self.assertEqual(summary({"content_base64": "x" * 10000, "nodes": [{}] * 10000}),
                         {"content_base64": {"omitted_characters": 10000}, "nodes": {"count": 10000}})
