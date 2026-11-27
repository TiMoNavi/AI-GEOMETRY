from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from angrid.call_log import CallLog, summary
from tests.test_documents import call, request, serve


class ExecutionJournalTests(unittest.TestCase):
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
