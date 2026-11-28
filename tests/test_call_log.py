from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from angrid.transport.call_log import CallLog, summary, visualization_receipt
from tests.test_documents import call, request, serve


class ExecutionJournalTests(unittest.TestCase):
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
        self.assertIn("停止原因 node_budget_reached", item["visualization"]["evidence_summary"])
        self.assertNotIn("接触", item["visualization"]["result_summary"])
        self.assertNotIn("见证点", item["visualization"].get("evidence_summary", ""))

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
