from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from http.client import HTTPConnection
from io import BytesIO
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from angrid.transport.server import create_server
from angrid.protocol.tools import tool_definitions


@contextmanager
def serve(db_path):
    with create_server(db_path=db_path) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .01})
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


def request(server, method, path, payload=None, extra_headers=None):
    binary = isinstance(payload, bytes)
    body = payload if binary or payload is None else json.dumps(payload)
    headers = {"Content-Type": "application/octet-stream" if binary else "application/json"}
    headers.update(extra_headers or {})
    with closing(HTTPConnection(*server.server_address, timeout=8)) as client:
        client.request(method, path, body=body, headers=headers)
        response = client.getresponse()
        data = response.read()
        return response.status, (json.loads(data) if response.getheader("Content-Type").startswith("application/json") else data)


def call(server, doc_id, tool, args=None, **opts):
    path = f"/api/documents/{doc_id}/tools/call"
    status, response = request(server, "POST", path, {"tool": tool, "args": args or {}, **opts})
    assert status == 200, response
    return response


class DocumentTests(unittest.TestCase):
    def test_finding_evidence_is_portable_and_keeps_its_original_journal(self):
        with TemporaryDirectory() as tmp, serve(Path(tmp) / "first.db") as source:
            version = call(source, "default", "history_read", {"limit": 1})["state"]
            _, journal = request(source, "GET", "/api/documents/default/calls?limit=1")
            ref = str(journal["calls"][0]["id"])
            saved = call(source, "default", "project-save-finding",
                         {"id": "fit", "title": "Fit", "summary": "Measured", "evidence_call_ids": [ref, "9999"]},
                         expected_revision=version["revision"])
            self.assertNotIn("evidence_source", saved["result"])
            state = saved["state"]
            fork = call(source, "default", "branch_project", {"name": "Fork"}, call_id="fork-fit",
                        session_id=state["session_id"], expected_revision=state["revision"])["result"]["document"]["id"]
            finding = call(source, fork, "project-list-findings")["result"]["findings"][0]
            origin = finding["evidence_source"]
            self.assertEqual(origin["document_id"], "default")
            self.assertEqual(set(origin["calls"]), {ref})
            self.assertEqual(origin["calls"][ref]["tool"], "history_read")
            self.assertEqual(origin["calls"][ref]["status"], "ok")
            for doc_id in ("default", fork):
                status, data = request(source, "GET", f"/api/documents/{doc_id}/file")
                self.assertEqual(status, 200)
                with serve(Path(tmp) / ("other-" + doc_id + ".db")) as other:
                    call(other, "default", "state_read")
                    status, imported = request(other, "POST", "/api/documents/import", data)
                    self.assertEqual(status, 201, imported)
                    copy_id = imported["document"]["id"]
                    copied = call(other, copy_id, "project-list-findings")["result"]["findings"][0]
                    self.assertEqual(copied, finding)

    def test_replay_notes_route_pages_only_selected_trace_notes(self):
        with TemporaryDirectory() as directory, serve(Path(directory) / "workspace.db") as server:
            store = server.agent._store("default")
            store.add_event("default", "assistant", "progress", "阶段一", "trace-a")
            store.add_event("default", "assistant", "activity", "内部活动", "trace-a")
            store.add_event("default", "assistant", "progress", "阶段二", "trace-a")
            store.add_event("default", "assistant", "progress", "另一轮", "trace-b")
            endpoint = "/api/documents/default/agent/replay"

            status, first = request(server, "GET", endpoint + "?trace_id=trace-a&limit=1")
            status2, second = request(server, "GET", endpoint +
                                      f"?trace_id=trace-a&after={first['next_after']}&limit=2")

            self.assertEqual(status, 200)
            self.assertEqual(status2, 200)
            self.assertEqual([event["content"] for event in first["events"]], ["阶段一"])
            self.assertEqual([event["content"] for event in second["events"]], ["阶段二"])
            self.assertIsNone(second["next_after"])
            self.assertEqual(request(server, "GET", endpoint + "?trace_id=x&trace_id=x")[0], 400)

    def test_project_agent_settings_enforce_model_import_precision(self):
        with TemporaryDirectory() as directory, serve(Path(directory) / "workspace.db") as server:
            status, payload = request(server, "POST", "/api/documents", {"name": "Precision"})
            self.assertEqual(status, 201)
            document_id = payload["document"]["id"]
            settings = {"import_voxel_size_m": 0.1, "minimum_cell_size_m": 0.05}
            status, payload = request(server, "POST", f"/api/documents/{document_id}/agent/settings",
                                     {"project_settings": settings})
            self.assertEqual(status, 200)
            self.assertEqual(payload["project_settings"], settings)

            status, rejected = request(server, "POST", f"/api/documents/{document_id}/tools/call",
                                       {"tool": "import_model", "args": {
                                           "source_path": "missing.glb", "voxel_size_m": 0.01}})
            self.assertEqual(status, 400)
            self.assertIn("最小", rejected["error"])

            status, defaulted = request(server, "POST", f"/api/documents/{document_id}/tools/call",
                                        {"tool": "import_model", "args": {"source_path": "missing.glb"}})
            self.assertEqual(status, 200)
            self.assertEqual(defaulted["status"], "failed")
            self.assertNotIn("最小计算格宽", defaulted.get("error", ""))

    def test_import_retries_keep_original_precision_after_settings_change(self):
        args = {"source_path": "GLTF/AI_Geometry_Input.glb", "part_ids": ["A002"]}
        with TemporaryDirectory() as directory, serve(Path(directory) / "workspace.db") as server:
            doc = request(server, "POST", "/api/documents", {"name": "Retry"})[1]["document"]["id"]
            path = f"/api/documents/{doc}"
            imports = []
            revision = 0
            for call_id, supplied in (("implicit", args), ("explicit", {**args, "voxel_size_m": 0.1})):
                command = {"tool": "import_model", "args": supplied, "call_id": call_id,
                           "expected_revision": revision}
                status, receipt = request(server, "POST", path + "/tools/call", command)
                self.assertEqual((status, receipt["status"]), (200, "ok"), receipt)
                revision = receipt["state"]["revision"]
                imports.append((command, receipt))
            settings = {"import_voxel_size_m": 0.4, "minimum_cell_size_m": 0.2}
            self.assertEqual(request(server, "POST", path + "/agent/settings", {"project_settings": settings})[0], 200)
            for command, receipt in imports:
                self.assertEqual(request(server, "POST", path + "/tools/call", command), (200, receipt))
            changed = {**imports[1][0], "args": args}
            self.assertEqual(request(server, "POST", path + "/tools/call", changed)[1]["error_code"], "call_id_conflict")
            self.assertEqual(call(server, doc, "import_model", args, call_id="new", expected_revision=revision)
                             ["result"]["voxel_size_m"], 0.4)

            # A pre-upgrade HTTP receipt persisted only the effective voxel pitch.
            with server.documents.use(doc) as session, session.locked_store() as store:
                old_key = json.loads(store.get_receipt("implicit")[0])[:7]
                old_key[4]["voxel_size_m"] = 0.1
                store.db.execute("UPDATE receipts SET request=? WHERE id='implicit'",
                                 (json.dumps(old_key, separators=(",", ":"), sort_keys=True),))
            self.assertEqual(request(server, "POST", path + "/tools/call", imports[0][0]), (200, imports[0][1]))

            state = call(server, doc, "history_read")["state"]
            refine = {"tool": "geometry-refine-region", "args": {"target_cell_size_m": 0.25},
                      "call_id": "refine-attempt", "expected_revision": state["revision"]}
            first_attempt = request(server, "POST", path + "/tools/call", refine)
            self.assertEqual((first_attempt[0], first_attempt[1]["status"]), (200, "failed"))
            stricter = {"import_voxel_size_m": 0.5, "minimum_cell_size_m": 0.3}
            self.assertEqual(request(server, "POST", path + "/agent/settings", {"project_settings": stricter})[0], 200)
            self.assertEqual(request(server, "POST", path + "/tools/call", refine), first_attempt)
            fresh = {**refine, "call_id": "fresh-attempt"}
            self.assertEqual(request(server, "POST", path + "/tools/call", fresh)[0], 400)

    def test_catalog_reports_persistent_file_locations(self):
        with TemporaryDirectory(dir=".") as directory:
            db = Path(directory).resolve() / "workspace.db"
            with serve(os.path.relpath(db)) as server:
                status, catalog = request(server, "GET", "/api/documents")
                self.assertEqual(status, 200)
                self.assertEqual(catalog["default_document_path"], str(db))
                self.assertEqual(catalog["project_directory"], str(db) + ".documents")
                doc = request(server, "POST", "/api/documents", {"name": "Test"})[1]["document"]
                self.assertEqual(call(server, doc["id"], "state_read")["result"]["world"]["cell_size_m"], .1)
                self.assertTrue((Path(catalog["project_directory"]) / (doc["id"] + ".angrid")).is_file())
        with serve(":memory:") as server:
            _, catalog = request(server, "GET", "/api/documents")
            self.assertIsNone(catalog["project_directory"])
            self.assertIsNone(catalog["default_document_path"])

    def test_workspace_project_tools_create_and_branch_documents(self):
        with TemporaryDirectory() as directory, serve(Path(directory) / "workspace.db") as server:
            state = call(server, "default", "history_read")["state"]
            created = call(server, "default", "create_project", {"name": "工具创建工程"},
                           session_id=state["session_id"], expected_revision=state["revision"],
                           call_id="create-project-once")
            created_id = created["result"]["document"]["id"]
            self.assertEqual(created["result"]["document"]["name"], "工具创建工程")
            self.assertEqual(created["state"]["revision"], state["revision"])
            self.assertEqual(call(server, "default", "create_project", {"name": "工具创建工程"},
                                  session_id=state["session_id"], expected_revision=state["revision"],
                                  call_id="create-project-once")["result"], created["result"])
            changed = call(server, "default", "create_project", {"name": "重复 ID 不同参数"},
                           session_id=state["session_id"], expected_revision=state["revision"],
                           call_id="create-project-once")
            self.assertEqual(changed["error_code"], "call_id_conflict")

            branched = call(server, "default", "branch_project",
                            {"name": "从第二步分出", "source_branch": "main", "step": 2},
                            session_id=state["session_id"], expected_revision=state["revision"],
                            call_id="branch-project-once")
            self.assertEqual(call(server, "default", "branch_project",
                                  {"name": "从第二步分出", "source_branch": "main", "step": 2},
                                  session_id=state["session_id"], expected_revision=state["revision"],
                                  call_id="branch-project-once")["result"], branched["result"])
            branch_id = branched["result"]["document"]["id"]
            self.assertNotEqual(branch_id, created_id)
            self.assertEqual(branched["result"]["source"],
                             {"id": "default", "name": "默认工作台", "branch": "main", "step": 2})
            branched_state = call(server, branch_id, "history_read", {"limit": 0})["state"]
            self.assertEqual((branched_state["branch"], branched_state["head"], branched_state["tip"]),
                             ("main", 2, 3))
            self.assertNotEqual(branched_state["session_id"], state["session_id"])
            self.assertEqual(call(server, "default", "history_read", {"limit": 0})["state"], state)
            names = {tool["name"] for tool in request(server, "GET", "/api/tools")[1]["tools"]}
            self.assertTrue({"create_project", "branch_project"} <= names)

    def test_browser_editor_lease_excludes_other_pages(self):
        with TemporaryDirectory() as directory, serve(Path(directory) / "workspace.db") as server:
            doc = request(server, "POST", "/api/documents", {"name": "独占工程"})[1]["document"]
            path = f"/api/documents/{doc['id']}"
            origin = {"Origin": f"http://127.0.0.1:{server.server_port}"}
            first = {"owner_id": "page-one", "action": "acquire"}
            second = {"owner_id": "page-two", "action": "acquire"}

            self.assertEqual(request(server, "POST", path + "/lease", first, origin)[0], 200)
            status, busy = request(server, "POST", path + "/lease", second, origin)
            self.assertEqual((status, busy["error_code"]), (423, "document_in_use"))

            tool_path = path + "/tools/call"
            read = {"tool": "history_read", "args": {}, "owner_id": "page-one"}
            self.assertEqual(request(server, "POST", tool_path, read, origin)[1]["status"], "ok")
            for tool_name in ("state_read", "history_read"):
                status, result = request(server, "POST", tool_path, {
                    "tool": tool_name, "args": {}, "owner_id": "page-two"}, origin)
                self.assertEqual((status, result["status"], result["state"]["head"]), (200, "ok", 0))
            for tool_name in ("history_undo", "set_region_focus"):
                status, denied = request(server, "POST", tool_path, {
                    "tool": tool_name, "args": {}, "owner_id": "page-two"}, origin)
                self.assertEqual((status, denied["error_code"]), (409, "editor_lease_lost"))
            write = {"tool": "generate_stack", "args": {"size": 2, "base_version": 0},
                     "expected_revision": 0, "owner_id": "page-two"}
            status, blocked = request(server, "POST", tool_path, write, origin)
            self.assertEqual((status, blocked["error_code"]), (409, "editor_lease_lost"))
            write.pop("owner_id")
            status, blocked = request(server, "POST", tool_path, write, origin)
            self.assertEqual((status, blocked["error_code"]), (423, "document_in_use"))

            self.assertEqual(request(server, "POST", path + "/lease",
                                     {"owner_id": "page-one", "action": "release"}, origin)[0], 200)
            self.assertEqual(request(server, "POST", path + "/lease", second, origin)[0], 200)

    def test_isolated_sessions_writes_and_reopen(self):
        with TemporaryDirectory() as directory:
            db = Path(directory) / "legacy.sqlite3"
            with serve(db) as server:
                docs = [request(server, "POST", "/api/documents", {"name": name})[1]["document"]
                        for name in ("椅子 A", "椅子 B")]
                a, b = [doc["id"] for doc in docs]
                sessions = [call(server, doc_id, "history_read")["state"] for doc_id in (a, b)]
                self.assertNotEqual(sessions[0]["session_id"], sessions[1]["session_id"])
                self.assertEqual(call(server, b, "generate_stack", {"size": 2, "base_version": 0}, expected_revision=0,
                                      session_id=sessions[0]["session_id"])["error_code"], "session_conflict")
                # Hold an actual document transaction lock while another file is edited over HTTP.
                with server.documents.use(a) as session_a, session_a._lock:
                    self.assertEqual(call(server, b, "generate_stack", {"size": 3, "base_version": 0},
                                          expected_revision=0, call_id="same-id")["status"], "ok")
                self.assertEqual(call(server, a, "generate_stack", {"size": 2, "base_version": 0},
                                      expected_revision=0, call_id="same-id")["status"], "ok")
                with ThreadPoolExecutor(2) as pool:
                    futures = [pool.submit(call, server, a, "select_top", {}, expected_revision=1) for _ in range(2)]
                    self.assertEqual(sorted(f.result()["status"] for f in futures), ["failed", "ok"])
                for doc_id, count in [(a, 8), (b, 27), ("default", 27)]:
                    self.assertEqual(len(call(server, doc_id, "state_read")["result"]["world"]["entities"]), count)
            with serve(db) as server:
                self.assertEqual({d["id"] for d in server.documents.catalog()["documents"]}, {"default", a, b})
                self.assertEqual(len(call(server, a, "state_read")["result"]["selection"]), 4)
                self.assertEqual(call(server, b, "state_read")["result"]["selection"], [])

    def test_native_snapshot_and_copy_roundtrip(self):
        with TemporaryDirectory() as directory, serve(Path(directory) / "workspace.db") as server:
            doc_id = "default"
            state = call(server, doc_id, "history_undo", expected_revision=0)["state"]
            state = call(server, doc_id, "translate", {"base_version": state["world_version"], "ids": state["selection"],
                         "unit": "m", "delta": [.5, 0, 0]}, expected_revision=state["revision"])["state"]
            self.assertNotEqual(state["branch"], "main")
            chosen = {"branch": state["branch"], "step": state["head"], "entity_id": state["selection"][0]}
            state = call(server, doc_id, "set_region_focus", chosen, expected_revision=state["revision"])["state"]
            result = call(server, doc_id, "import_model", {"source_path": "GLTF/AI_Geometry_Input.glb",
                          "part_ids": ["A002"], "voxel_size_m": .25}, expected_revision=state["revision"])
            ref = result["result"]["asset_ref"]
            manifest = call(server, doc_id, "read_geometry_asset", {"asset_ref": ref})["result"]
            status, data = request(server, "GET", "/api/documents/default/file")
            self.assertEqual((status, data[:16]), (200, b"SQLite format 3\x00"))
            status, copied = request(server, "POST", "/api/documents/import", data)
            self.assertEqual(status, 201, copied)
            new_id = copied["document"]["id"]
            self.assertNotEqual(new_id, doc_id)
            state1 = call(server, new_id, "history_read")["state"]
            for k in ("branch", "branches", "head", "tip", "region_focus", "selection", "revision"):
                self.assertEqual(state1[k], result["state"][k])
            for branch in state1["branches"]:
                self.assertEqual(call(server, new_id, "state_read", {"branch": branch})["result"],
                                 call(server, doc_id, "state_read", {"branch": branch})["result"])
            self.assertEqual(call(server, new_id, "read_geometry_asset", {"asset_ref": ref})["result"], manifest)
            call(server, new_id, "history_undo", expected_revision=state1["revision"])
            self.assertEqual(call(server, doc_id, "history_read")["state"], result["state"])
            self.assertEqual(request(server, "POST", "/api/documents/import", b"unrelated")[0], 400)
            corrupt = Path(directory) / "corrupt.angrid"
            corrupt.write_bytes(data)
            with closing(sqlite3.connect(corrupt)) as broken:
                broken.execute("UPDATE branches SET parent=name")
                broken.commit()
            self.assertEqual(request(server, "POST", "/api/documents/import", corrupt.read_bytes())[0], 400)
            self.assertEqual(len(server.documents.catalog()["documents"]), 2)

    def test_roundtrip_cursor_in_the_inherited_prefix_of_a_fork(self):
        with TemporaryDirectory() as directory, serve(Path(directory) / "workspace.db") as server:
            state = call(server, "default", "history_undo", expected_revision=0)["state"]
            state = call(server, "default", "translate", {
                "base_version": state["world_version"], "ids": state["selection"],
                "unit": "m", "delta": [.5, 0, 0],
            }, expected_revision=state["revision"])["state"]
            for _ in range(2):
                state = call(server, "default", "history_undo", expected_revision=state["revision"])["state"]
            self.assertNotEqual(state["branch"], "main")
            self.assertEqual(state["head"], 1)
            status, data = request(server, "GET", "/api/documents/default/file")
            self.assertEqual(status, 200)
            status, imported = request(server, "POST", "/api/documents/import", data)
            self.assertEqual(status, 201, imported)
            doc_id = imported["document"]["id"]
            copied = call(server, doc_id, "history_read")["state"]
            self.assertEqual((copied["branch"], copied["head"]), (state["branch"], 1))
            redo = call(server, doc_id, "history_redo", expected_revision=copied["revision"])
            self.assertEqual(redo["state"]["head"], 2)

    def test_legacy_workspace_import_migrates_known_optional_indexes(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / "pre-documents.db"
            target = Path(directory) / "server.db"
            with serve(source) as server:
                state = call(server, "default", "history_read")["state"]
                call(server, "default", "translate",
                     {"base_version": state["world_version"], "ids": state["selection"], "unit": "m",
                      "delta": [.25, 0, 0]}, expected_revision=state["revision"])
            with closing(sqlite3.connect(source)) as old:
                old.execute("DROP TABLE document")
                old.execute("DROP TABLE region_focus")
                old.execute("DROP TABLE octree_nodes")
                old.execute("DROP TABLE octree_parts")
                old.commit()
            with serve(target) as server:
                status, imported = request(server, "POST", "/api/documents/import", source.read_bytes())
                self.assertEqual(status, 201, imported)
                doc_id = imported["document"]["id"]
                self.assertEqual(imported["document"]["name"], "Imported document")
                new_state = call(server, doc_id, "history_read")["state"]
                self.assertEqual((new_state["head"], new_state["world_version"]), (4, 3))

    def test_legacy_default_database_and_url_are_migrated_in_place(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "legacy-default.sqlite3"
            with serve(path) as server:
                self.assertEqual(call(server, "default", "history_read")["status"], "ok")
            with closing(sqlite3.connect(path)) as old:
                for table in ("document", "region_focus", "octree_nodes", "octree_parts"):
                    old.execute(f"DROP TABLE {table}")
                old.commit()
            with serve(path) as server:
                self.assertEqual(server.documents.catalog()["documents"], [
                    {"id": "default", "name": "默认工作台"}])
                status, catalog = request(server, "GET", "/api/tools")
                self.assertEqual(status, 200)
                self.assertEqual(catalog["tools"], tool_definitions())
                self.assertEqual(call(server, "default", "history_read")["status"], "ok")

    def test_native_import_rejects_missing_geometry_references(self):
        with TemporaryDirectory() as directory, serve(Path(directory) / "server.db") as server:
            state = call(server, "default", "history_read")["state"]
            imported = call(server, "default", "import_model",
                            {"source_path": "GLTF/AI_Geometry_Input.glb", "part_ids": ["A002"],
                             "voxel_size_m": .5}, expected_revision=state["revision"])
            asset_ref = imported["result"]["asset_ref"]
            state = imported["state"]
            call(server, "default", "instantiate_geometry_asset",
                 {"asset_ref": asset_ref, "entity_id": "missing-asset", "translation_m": [0, 0, 0],
                  "base_version": state["world_version"]}, expected_revision=state["revision"])
            with server.documents.use("default") as session:
                with session._lock, session._store.atomic():
                    session._store.db.execute("DELETE FROM octree_nodes WHERE part IN "
                                              "(SELECT id FROM octree_parts WHERE asset_ref=?)", (asset_ref,))
                    session._store.db.execute("DELETE FROM octree_surface_refs WHERE part IN "
                                              "(SELECT id FROM octree_parts WHERE asset_ref=?)", (asset_ref,))
                    session._store.db.execute("DELETE FROM octree_query_assets WHERE asset_ref=?",
                                              (asset_ref,))
                    session._store.db.execute("DELETE FROM octree_query_parts WHERE part IN "
                                              "(SELECT id FROM octree_parts WHERE asset_ref=?)", (asset_ref,))
                    session._store.db.execute("DELETE FROM octree_parts WHERE asset_ref=?", (asset_ref,))
                    session._store.db.execute("DELETE FROM assets WHERE id=?", (asset_ref,))
            _, raw = request(server, "GET", "/api/documents/default/file")
            status, result = request(server, "POST", "/api/documents/import", raw)
            self.assertEqual(status, 400, result)
            self.assertIn("unknown asset_ref", result["error"])
            self.assertEqual(len(server.documents.catalog()["documents"]), 1)
