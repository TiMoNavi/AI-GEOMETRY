from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event
import unittest
from unittest.mock import patch

from angrid.application.session import Session
from angrid.persistence.records import replay
from angrid.protocol.tools import tool_definitions
from angrid.core.world import read_json


EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "m1"


class HistoryTools(unittest.TestCase):
    def setUp(self):
        self.archive = read_json(EXAMPLES / "three_steps.json")
        self.session = Session.from_record(self.archive)
        self.addCleanup(self.session.close)

    def test_agent_visibility_marks_cell_and_source_detail_operations_as_diagnostic(self):
        definitions = {tool["name"]: tool for tool in tool_definitions()}

        for name in ("geometry-observe-cells", "geometry-read-cell-surface",
                     "geometry-refine-region", "analyze_geometry_components"):
            with self.subTest(name=name):
                self.assertEqual(definitions[name]["agent_visibility"], "diagnostic")
        self.assertEqual(definitions["query_entity_relation"]["agent_visibility"], "default")
        self.assertEqual(definitions["query_entity_relation"]["inputSchema"]["properties"]
                         ["query_options"]["properties"]["source_policy"]["default"], "adaptive_cells")

    def write(self, name, **args):
        return self.session.invoke(name, args, expected_revision=self.session.revision)

    def test_finding_retry_preserves_freeform_measurements_and_snapshot(self):
        args = {"id": "fit", "title": "Fit", "summary": "Contact", "evidence_call_ids": ["12"],
                "details": {"measurements": [{"centre_m": [3.0, 0.1]}]}}
        first = self.session.invoke("project-save-finding", args, call_id="save-fit", expected_revision=0)
        self.assertEqual(first["status"], "ok", first)
        self.assertEqual(first["result"]["step"], 3)
        self.assertEqual(self.session.invoke("project-save-finding", args, call_id="save-fit",
                                             expected_revision=0), first)
        self.assertEqual(self.session.invoke("project-list-findings", {})["result"]["findings"], [first["result"]])

    def test_findings_can_be_recalled_from_one_snapshot_without_moving_the_cursor(self):
        fact = {"id": "offset", "title": "Offset", "summary": "Original position"}
        original = self.write("project-save-finding", **fact)["result"]
        self.write("history_undo")
        self.write("translate", base_version=1, ids=self.session.selection, unit="m", delta=[.25, 0, 0])
        moved = self.write("project-save-finding", **{**fact, "summary": "Moved position"})["result"]
        self.assertNotEqual(original["branch"], moved["branch"])
        self.assertEqual(original["step"], moved["step"])
        for query, expected in [
            ({"branch": original["branch"], "step": original["step"]}, [original]),
            ({"step": moved["step"]}, [moved]),
            ({"branch": original["branch"]}, []),  # Its saved head is still at the undo position.
            ({}, [moved, original]),
        ]:
            with self.subTest(query=query):
                reply = self.session.invoke("project-list-findings", query)
                self.assertEqual(reply["result"]["findings"], expected)
                self.assertEqual((reply["state"]["branch"], reply["state"]["head"]), (moved["branch"], moved["step"]))

    def test_read_pages_details_and_definitions_without_moving_head(self):
        tools = {tool["name"]: tool for tool in tool_definitions()}
        for name, definition in tools.items():
            self.assertIn(definition["octree_usage"], {"none", "conditional", "used"})
            self.assertEqual(definition["title"].endswith(" [非八叉树]"), definition["octree_usage"] == "none", name)
        self.assertEqual(tools["geometry-measure-surface-area"]["title"], "geometry-measure-surface-area [非八叉树]")
        self.assertEqual(tools["geometry-split-part"]["octree_usage"], "conditional")
        self.assertEqual(tools["geometry-observe-cells"]["octree_usage"], "used")
        self.assertTrue(all(tool["tool_group"] in {"model", "geometry", "motion", "project", "history", "view"}
                            for tool in tools.values()))
        self.assertEqual(tools["geometry-measure-surface-area"]["tool_group"], "geometry")
        self.assertEqual(tools["geometry-rotate"]["effect"], "world_write")
        self.assertEqual(tools["create_project"]["tool_group"], "project")
        self.assertEqual({name for name, tool in tools.items() if tool["annotations"]["readOnlyHint"]},
                         {"history_read", "capture_view", "state_read", "project-list-findings", "query_cube_clearance",
                          "query_scene_distance", "query_entity_relation", "geometry-transform-datum", "geometry-measure-constraint",
                          "geometry-solve-translation",
                          "geometry-preview-split-components", "geometry-prioritize-cell-regions", "geometry-query-spatial",
                          "list_geometry_parts", "geometry-locate-bounds", "query_entity_bounds", "analyze_geometry_components",
                          "query_point_to_part", "geometry-measure-projection-distance",
                          "geometry-measure-projection", "geometry-measure-volume", "geometry-find-section",
                          "geometry-derive-equal-area-profile", "geometry-query-projection-containment",
                          "geometry-inspect-planar-patch", "geometry-analyze-recesses", "geometry-survey-surface-levels",
                          "geometry-match-planar-landmarks", "motion-check-translation", "motion-check-rotation",
                          "resume_geometry_query", "geometry-measure-section",
                          "geometry-select-cells", "geometry-measure-cells", "geometry-bound-cell-volume", "geometry-align-cells", "geometry-locate-cell-anchor",
                          "geometry-measure-cell-clearance", "geometry-group-cells", "geometry-combine-cells",
                          "geometry-find-cell-sections", "geometry-compare-cell-footprints",
                          "geometry-measure-cell-footprint-distance", "geometry-measure-cell-opening-distance",
                          "geometry-measure-cell-support-contact",
                          "geometry-check-cell-passage", "geometry-track-cell-layers", "geometry-compare-cell-material",
                          "geometry-fit-cell-datum", "geometry-measure-cell-datum-angle",
                          "motion-check-cell-rotation", "motion-check-cell-translation", "geometry-match-cell-features",
                          "geometry-match-section-contours",
                          "geometry-measure-surface-area", "geometry-observe-cells", "geometry-read-cell-surface",
                          "geometry-measure-plane-angle", "geometry-inspect-surface-region",
                          "model-export-geometry", "model-export-posed-glb", "geometry-list-children", "geometry-preview-plate-hole",
                          "read_geometry_asset", "resolve_region", "read_region_focus"})
        self.assertTrue({"geometry-edit-plate-hole", "geometry-create-assembly", "geometry-reparent-entity",
                         "geometry-create-plate"} <= tools.keys())
        newest = self.session.invoke("history_read", {"limit": 2})
        self.assertEqual([s["step"] for s in newest["result"]["steps"]], [2, 3])
        self.assertEqual(newest["state"]["revision"], 0)
        self.assertEqual(newest["state"]["undo_step"]["tool"], "translate")
        self.assertIsNone(newest["state"]["redo_step"])
        self.assertNotIn("changes", newest["result"]["steps"][1])
        older = self.session.invoke("history_read", {"before_step": newest["result"]["next_before_step"]})
        self.assertEqual([s["step"] for s in older["result"]["steps"]], [1])
        self.assertIsNone(older["result"]["next_before_step"])
        detail = self.session.invoke("history_read", {"limit": 0, "step": 2, "include_record": True})
        self.assertEqual(detail["result"]["steps"], [])
        self.assertEqual(detail["result"]["step"], self.archive["steps"][1])
        detail["result"]["record"]["steps"].clear()
        self.assertEqual(self.session.record, self.archive)
        for invalid in ({"step": 4}, {"branch": "unknown"}, {"limit": True}, {"limit": 101}):
            reply = self.session.invoke("history_read", invalid)
            self.assertEqual((reply["status"], reply["state"]["revision"]), ("failed", 0))
        self.assertEqual(self.session.call("history_read", {"limit": 0}, "")["state"], newest["state"])

    def test_undo_and_redo_restore_selection_and_geometry_without_running_tools(self):
        with patch.object(Session, "_execute", side_effect=AssertionError("reran a geometry tool")):
            for name, head in [("history_undo", 2), ("history_undo", 1), ("history_undo", 0),
                               ("history_redo", 1), ("history_redo", 2), ("history_redo", 3)]:
                result = self.write(name)
                self.assertEqual((result["status"], result["state"]["head"]), ("ok", head))
                self.assertEqual((self.session.world, self.session.selection), replay(self.archive, head))
                self.assertEqual(result["state"]["can_undo"], head > 0)
                self.assertEqual(result["state"]["can_redo"], head < 3)
            self.assertEqual(self.write("history_redo")["status"], "failed")
            self.assertEqual(self.session.revision, 6)
            self.assertEqual(self.session.record, self.archive)

    def test_off_tip_attempts_keep_future_and_successful_edit_forks(self):
        self.write("history_undo")
        self.assertEqual(self.write("select_ids", ids=["absent"])["status"], "failed")
        self.assertEqual(self.write("select_top")["status"], "ok")
        unchanged = self.write("translate", base_version=1, ids=self.session.selection,
                               unit="m", delta=[0, 0, 0])
        self.assertEqual(unchanged["state"]["branches"], ["main"])
        self.assertTrue(unchanged["state"]["can_redo"])
        self.assertEqual((self.session.head, self.session.world["version"]), (2, 1))
        self.assertEqual(self.session.record["steps"], self.archive["steps"])
        self.assertEqual([s["status"] for s in self.session.record["attempts"]], ["failed", "ok", "ok"])
        fork = self.write("translate", base_version=1, ids=self.session.selection, unit="m", delta=[.25, 0, 0])
        name = fork["state"]["branch"]
        self.assertNotEqual(name, "main")
        self.assertEqual(self.session.record["parent_branch"], "main")
        self.assertEqual(self.session.record["fork_step"], 2)
        self.assertEqual(self.session.record["steps"][:2], self.archive["steps"][:2])
        fork_end = deepcopy(self.session.world)
        self.assertEqual((fork_end, self.session.selection), replay(self.session.record))
        self.assertNotEqual(fork_end, replay(self.archive)[0])
        old = self.session.invoke("history_read", {"branch": "main", "step": 3})
        self.assertEqual(old["result"]["step"], self.archive["steps"][2])
        self.assertEqual(old["state"]["branch"], name)
        self.assertEqual(self.write("history_switch", branch="main")["state"]["head"], 2)
        self.write("history_redo")
        self.assertEqual((self.session.world, self.session.selection), replay(self.archive))
        self.write("history_switch", branch=name)
        self.assertEqual(self.session.world, fork_end)

    def test_failed_and_unchanged_entries_remain_inspectable_and_are_skipped(self):
        self.assertEqual(self.write("generate_stack", base_version=2)["status"], "failed")
        self.write("select_top")
        self.write("translate", base_version=2, ids=self.session.selection, unit="m", delta=[0, 0, 0])
        end = (deepcopy(self.session.world), self.session.selection.copy())
        self.assertEqual(self.session.head, 6)
        self.assertEqual(self.session.invoke("history_read", {})["state"]["undo_step"]["step"], 3)
        undone = self.write("history_undo")["state"]
        self.assertEqual((undone["head"], undone["redo_step"]["step"]), (2, 3))
        self.assertEqual(self.write("history_redo")["state"]["head"], 6)
        self.assertEqual((self.session.world, self.session.selection), end)
        self.assertEqual(self.session.invoke("history_read", {"step": 4})["result"]["step"]["status"], "failed")

    def test_revision_is_required_and_serializes_concurrent_writes(self):
        for name, args in [("select_top", {}), ("history_undo", {}), ("history_switch", {"branch": "main"})]:
            self.assertEqual(self.session.invoke(name, args)["status"], "failed")
        gate = Barrier(2)

        def undo():
            gate.wait()
            return self.session.invoke("history_undo", {}, expected_revision=0)

        with ThreadPoolExecutor(max_workers=2) as pool:
            calls = [pool.submit(undo) for _ in range(2)]
            self.assertEqual(sorted(call.result()["status"] for call in calls), ["failed", "ok"])
        self.write("history_redo")
        stale = self.session.invoke("select_ids", {"ids": []}, expected_revision=0)
        self.assertEqual(stale["status"], "failed")
        self.assertEqual((stale["state"]["head"], stale["state"]["revision"]), (3, 2))
        self.assertEqual(self.session.record["steps"], self.archive["steps"])

    def test_concurrent_identical_edits_fork_once_and_return_the_original_receipt(self):
        self.write("history_undo")
        args = {"ids": self.session.selection.copy(), "delta": [.25, 0, 0], "base_version": 1, "unit": "m"}
        envelope = {"call_id": "move-1", "tool_version": 1, "branch": "main", "expected_revision": 1}
        gate = Barrier(2)

        def move():
            gate.wait()
            return self.session.invoke("translate", args, **envelope)

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(move) for _ in range(2)]
            first, second = (future.result() for future in futures)
        self.assertEqual(first, second)
        self.assertEqual(first["status"], "ok")
        self.assertEqual((self.session.revision, self.session.head, self.session.world["version"]), (2, 3, 2))
        step = self.session.record["steps"][-1]
        self.assertEqual((step["call_id"], step["tool_version"], len(step["changes"])), ("move-1", 1, 9))
        restored = Session.from_record(self.session.record)
        self.assertEqual((restored.world, restored.selection), (self.session.world, self.session.selection))

        self.write("history_switch", branch="main")
        self.write("history_redo")
        first["result"]["step"]["changes"].clear()
        first["state"]["selection"].clear()
        retry = self.session.invoke("translate", dict(reversed(list(args.items()))), **envelope)
        self.assertEqual(retry, second)
        self.assertNotEqual(retry["state"]["branch"], self.session.branch)
        self.assertEqual((self.session.revision, self.session.record), (4, self.archive))

    def test_call_id_conflicts_and_failed_edits_are_retried_without_new_history(self):
        envelope = {"call_id": "edit-1", "tool_version": 1, "branch": "main", "expected_revision": 0}
        args = {"ids": ["missing"]}
        failed = self.session.invoke("select_ids", args, **envelope)
        self.assertEqual((failed["error_code"], failed["state"]["revision"]), ("invalid_arguments", 1))
        self.assertEqual(self.session.invoke("select_ids", args, **envelope), failed)
        for tool, new_args, options in (
                ("select_ids", {"ids": []}, {}),
                ("history_read", {}, {}),
                ("select_ids", args, {"branch": "other"}),
                ("select_ids", args, {"expected_revision": 1}),
                ("select_ids", args, {"tool_version": 2})):
            with self.subTest(tool=tool, args=new_args, options=options):
                conflict = self.session.invoke(tool, new_args, **{**envelope, **options})
                self.assertEqual(conflict["error_code"], "call_id_conflict")
        self.assertEqual((self.session.revision, self.session.head, self.session.world["version"]), (1, 4, 2))

    def test_keyed_history_reads_observe_latest_state_and_can_be_repeated(self):
        def read():
            return self.session.invoke("history_read", {"limit": 0}, call_id="read-1")

        first = read()
        self.write("history_undo")
        latest = read()
        self.assertEqual((first["call_id"], latest["call_id"]), ("read-1", "read-1"))
        self.assertEqual((first["state"]["head"], latest["state"]["head"], self.session.revision), (3, 2, 1))

    def test_reopen_rejects_previous_session_even_at_same_branch_and_revision(self):
        old_id = self.session.invoke("history_read", {})["state"]["session_id"]
        reopened = Session.from_record(self.archive)
        envelope = {"call_id": "undo-1", "branch": "main", "expected_revision": 0}
        stale = reopened.invoke("history_undo", {}, session_id=old_id, **envelope)
        self.assertEqual(stale["error_code"], "session_conflict")
        self.assertEqual((reopened.head, reopened.revision), (3, 0))
        current_id = stale["state"]["session_id"]
        self.assertNotEqual(current_id, old_id)
        fresh = reopened.invoke("history_undo", {}, session_id=current_id, **envelope)
        self.assertEqual((fresh["status"], reopened.head, reopened.revision), ("ok", 2, 1))
        self.assertEqual(reopened.record, self.archive)

    def test_cross_client_numeric_encodings_use_the_same_geometry_receipt(self):
        args = {"ids": self.session.selection.copy(), "delta": [1.0, -0.0, .125], "base_version": 2, "unit": "m"}
        envelope = {"call_id": "move-numbers", "expected_revision": 0}
        first = self.session.invoke("translate", args, **envelope)
        self.assertEqual(first["status"], "ok")
        retry = self.session.invoke("translate", {**args, "delta": [1, 0, .125]}, **envelope)
        self.assertEqual(retry, first)
        for changed in ({"delta": [True, 0, .125]}, {"base_version": 2.0}):
            conflict = self.session.invoke("translate", {**args, **changed}, **envelope)
            self.assertEqual(conflict["error_code"], "call_id_conflict")
        self.assertEqual(self.session.revision, 1)

    def test_capture_replays_edits_and_selection_across_steps_and_branches(self):
        def capture(args=None, **envelope):
            reply = self.session.invoke("capture_view", {"views": ["front"], "width": 112,
                                                        "height": 96, **(args or {})}, **envelope)
            self.assertEqual(reply["status"], "ok")
            return reply["result"]

        moved = capture()
        self.assertEqual((moved["branch"], moved["step"], moved["world_version"]), ("main", 3, 2))
        self.write("history_undo")
        stacked = capture()
        self.assertNotEqual(moved["images"][0]["data"], stacked["images"][0]["data"])
        self.assertNotEqual(stacked["images"][0]["data"], capture({"step": 1})["images"][0]["data"])
        self.assertEqual(capture({"step": 3}), moved)
        self.write("history_redo")
        self.assertEqual(capture(), moved)
        self.write("history_undo")
        self.write("translate", base_version=1, ids=self.session.selection, unit="m", delta=[.5, 0, 0])
        fork = capture()
        self.assertEqual((fork["step"], fork["world_version"]), (3, 2))
        self.assertNotEqual(fork["branch"], "main")
        self.assertNotEqual(fork["images"][0]["data"], moved["images"][0]["data"])
        self.assertEqual(capture(branch="main"), stacked)
        self.assertEqual(capture({"branch": "main", "step": 3}, branch="main"), moved)
        self.assertEqual((self.session.branch, self.session.revision), (fork["branch"], 4))

    def test_capture_defaults_and_invalid_inputs_leave_the_session_untouched(self):
        state = self.session.invoke("history_read", {"limit": 0})["state"]
        with patch("angrid.visualization.render.render_views", return_value=[]) as renderer:
            reply = self.session.invoke("capture_view", {}, call_id="capture-defaults")
            self.assertEqual((reply["state"], reply["call_id"]), (state, "capture-defaults"))
            renderer.assert_called_once_with(self.session.world, self.session.selection,
                                             ["front", "right", "top", "isometric"], 512, 512)
            for invalid in ({"views": []}, {"views": ["front"] * 2}, {"views": ["user"]},
                            {"views": "front"}, {"views": None}, {"width": 63}, {"height": 1025},
                            {"width": True}, {"step": 4}, {"step": None}, {"step": False},
                            {"branch": "gone"}, {"branch": None}, {"unexpected": 1}):
                with self.subTest(args=invalid):
                    failed = self.session.invoke("capture_view", invalid)
                    self.assertEqual((failed["error_code"], failed["state"]), ("invalid_arguments", state))
            conflict = self.session.invoke("capture_view", {"branch": "main"}, branch="different")
            self.assertEqual(conflict["error_code"], "branch_conflict")
            self.assertEqual(renderer.call_count, 1)
        self.assertEqual(self.session.record, self.archive)

    def test_capture_renders_a_bound_snapshot_while_another_client_edits(self):
        rendering, finish = Event(), Event()

        def slow_renderer(world, selection, views, width, height):
            rendering.set()
            self.assertTrue(finish.wait(timeout=5))
            expected_world, expected_selection = replay(self.archive, 3)
            self.assertEqual((world, selection), (expected_world, expected_selection))
            return []

        with patch("angrid.visualization.render.render_views", slow_renderer), ThreadPoolExecutor(max_workers=2) as pool:
            capture = pool.submit(self.session.call, "capture_view", {}, "")
            try:
                self.assertTrue(rendering.wait(timeout=5))
                edit = pool.submit(self.session.invoke, "history_undo", {}, expected_revision=0).result(timeout=5)
                self.assertEqual(edit["state"]["head"], 2)
            finally:
                finish.set()
            reply = capture.result(timeout=5)
        self.assertEqual((reply["result"]["step"], reply["state"]["head"], reply["state"]["revision"]), (3, 3, 0))
        self.assertEqual((self.session.head, self.session.revision), (2, 1))

    def test_state_read_returns_detached_single_steps_and_uses_the_branch_cursor(self):
        self.write("history_undo")
        fork = self.write("translate", base_version=1, ids=self.session.selection, unit="m", delta=[.5, 0, 0])
        with patch.object(self.session._store, "export_record", side_effect=AssertionError("loaded full archive")):
            for args, expected in (({}, 2), ({"step": 0}, 0), ({"step": 3}, 3)):
                reply = self.session.invoke("state_read", args, branch="main")
                self.assertEqual(reply["state"], fork["state"])
                result = reply["result"]
                world, selection = replay(self.archive, expected)
                self.assertEqual(result, {"branch": "main", "step": expected, "world": world,
                                          "world_version": world["version"], "selection": selection,
                                          "entry": self.archive["steps"][expected - 1] if expected else None})
            current = self.session.invoke("state_read", {})["result"]
            current["world"]["entities"].clear()
            current["entry"]["changes"].clear()
            current["selection"].clear()
            again = self.session.invoke("state_read", {})["result"]
            self.assertEqual((len(again["world"]["entities"]), len(again["entry"]["changes"]),
                              len(again["selection"])), (27, 9, 9))

    def test_precision_query_uses_the_same_historical_step_and_does_not_change_the_session(self):
        before = self.session.invoke("history_read", {"limit": 0})["state"]
        args = {"branch": "main", "step": 1, "entity_id": "cube-0-0-0",
                "point_m": [.125, .125, .125],
                "query_options": {"epsilon_m": .0001, "max_cells": 4,
                                  "source_policy": "exact_v1_cube"}}
        result = self.session.invoke("query_cube_clearance", args, branch="main",
                                     session_id=before["session_id"])
        self.assertEqual(result["status"], "ok")
        self.assertEqual((result["result"]["branch"], result["result"]["step"],
                          result["result"]["world_version"], result["result"]["verdict"]),
                         ("main", 1, 1, "inside"))
        self.assertEqual(result["result"]["interval_m"], [-.125, -.125])
        self.assertEqual(result["result"]["query_options"]["max_cells"], 4)
        self.assertEqual(result["result"]["visited_nodes"], 1)
        self.assertEqual(self.session.invoke("history_read", {"limit": 0})["state"], before)
        refused = self.session.invoke("query_cube_clearance", {
            **args, "query_options": {"source_policy": "voxel_only"}},
            branch="main", session_id=before["session_id"])
        self.assertEqual((refused["status"], refused["error_code"]), ("failed", "invalid_arguments"))
        self.assertEqual(self.session.record["steps"], self.archive["steps"])

    def test_scene_distance_reads_a_historical_step_with_per_call_search_budget(self):
        before = self.session.invoke("history_read", {"limit": 0})["state"]
        result = self.session.invoke("query_scene_distance", {
            "branch": "main", "step": 3, "point_m": [.125, .125, .875],
            "query_options": {"epsilon_m": .00001, "max_cells": 2048},
        }, branch="main", session_id=before["session_id"])
        self.assertEqual(result["status"], "ok", result)
        measurement = result["result"]
        self.assertEqual((measurement["branch"], measurement["step"], measurement["world_version"],
                          measurement["metric"], measurement["source_policy"]),
                         ("main", 3, 2, "point_to_solid_union_distance", "exact_v1_cube"))
        self.assertEqual(measurement["interval_m"], [.125, .125])
        self.assertEqual(measurement["query_options"]["max_cells"], 2048)
        self.assertEqual(self.session.invoke("history_read", {"limit": 0})["state"], before)

    def test_parametric_generator_writes_immutable_asset_without_world_geometry_changes(self):
        state = self.session.invoke("history_read", {"limit": 0})["state"]
        envelope = {"session_id": state["session_id"], "branch": "main",
                    "expected_revision": state["revision"], "call_id": "chair-1"}
        generated = self.session.invoke("generate_chair_asset", {}, **envelope)
        self.assertEqual(generated["status"], "ok")
        asset_ref = generated["result"]["asset_ref"]
        self.assertEqual(generated["result"]["voxel_grid"]["voxel_count"], 1216)
        self.assertEqual(self.session.head, 3)
        self.assertEqual(self.session.world["version"], 2)
        self.assertEqual(generated["state"]["revision"], state["revision"] + 1)
        reread = self.session.invoke("read_geometry_asset", {"asset_ref": asset_ref})
        self.assertEqual(reread["result"]["voxel_grid"]["voxel_count"], 1216)
        self.assertEqual([part["part_id"] for part in reread["result"]["parts"]],
                         ["seat", "back", "leg_front_left", "leg_front_right",
                          "leg_back_left", "leg_back_right"])
        retry = self.session.invoke("generate_chair_asset", {}, **envelope)
        self.assertEqual(retry, generated)
        again = self.session.invoke("generate_chair_asset", {}, expected_revision=generated["state"]["revision"])
        self.assertEqual(again["result"], generated["result"])
        self.assertEqual(again["state"]["revision"], generated["state"]["revision"])

    def test_generated_asset_survives_session_reopen_without_reopening_its_seed(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "assets.sqlite3"
            session = Session.from_record(self.archive, db_path=path)
            try:
                state = session.invoke("history_read", {})["state"]
                generated = session.invoke("generate_chair_asset", {}, session_id=state["session_id"],
                                           branch="main", expected_revision=0, call_id="chair")
                manifest = session.invoke("read_geometry_asset", {
                    "asset_ref": generated["result"]["asset_ref"]})["result"]
            finally:
                session.close()
            missing_seed = lambda: (_ for _ in ()).throw(FileNotFoundError("seed removed"))
            reopened = Session.from_record(missing_seed, db_path=path)
            try:
                restored = reopened.invoke("read_geometry_asset", {"asset_ref": manifest["asset_ref"]})
                self.assertEqual(restored["result"], manifest)
                self.assertEqual(reopened.invoke("history_read", {})["state"]["head"], 3)
            finally:
                reopened.close()

    def test_database_reopens_failed_off_tip_receipt_without_duplicating_the_attempt(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "session.sqlite"
            session = Session.from_record(self.archive, db_path=path)
            try:
                session.invoke("history_undo", {}, expected_revision=0)
                failed = session.invoke("select_ids", {"ids": ["missing"]}, expected_revision=1, call_id="failure")
            finally:
                session.close()
            restored = Session.from_record(None, db_path=path)
            try:
                self.assertEqual(restored.invoke("select_ids", {"ids": ["missing"]}, expected_revision=1,
                                                 call_id="failure"), failed)
                self.assertEqual(restored.revision, 2)
                main = restored.invoke("history_read", {"limit": 0, "include_record": True}, branch="main")["result"]
                self.assertEqual((main["head"], main["attempt_count"]), (2, 1))
                self.assertEqual(main["record"]["steps"], self.archive["steps"])
                self.assertEqual(main["record"]["attempts"][0]["call_id"], "failure")
            finally:
                restored.close()

    def test_receipt_failure_rolls_back_fork_and_active_world(self):
        self.write("history_undo")
        args = {"base_version": 1, "ids": self.session.selection.copy(), "unit": "m", "delta": [.25, 0, 0]}
        before = self.session.invoke("state_read", {})
        with patch.object(self.session._store, "put_receipt", side_effect=OSError("disk unavailable")):
            with self.assertRaises(OSError):
                self.session.invoke("translate", args, expected_revision=1, call_id="move")
        self.assertEqual(self.session.invoke("state_read", {}), before)
        retry = self.session.invoke("translate", args, expected_revision=1, call_id="move")
        self.assertEqual((retry["state"]["branches"], retry["state"]["revision"]), (["main", "branch-1"], 2))
