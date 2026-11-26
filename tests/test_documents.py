from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from http.client import HTTPConnection
from io import BytesIO
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from angrid.server import create_server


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


def request(server, method, path, payload=None):
    binary = isinstance(payload, bytes)
    body = payload if binary or payload is None else json.dumps(payload)
    with closing(HTTPConnection(*server.server_address, timeout=8)) as client:
        client.request(method, path, body=body, headers={"Content-Type": "application/octet-stream" if binary else "application/json"})
        response = client.getresponse()
        data = response.read()
        return response.status, (json.loads(data) if response.getheader("Content-Type").startswith("application/json") else data)


def call(server, doc_id, tool, args=None, **opts):
    path = f"/api/documents/{doc_id}/tools/call"
    status, response = request(server, "POST", path, {"tool": tool, "args": args or {}, **opts})
    assert status == 200, response
    return response


class DocumentTests(unittest.TestCase):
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
                self.assertEqual((status, len(catalog["tools"])), (200, 19))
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
                    session._store.db.execute("DELETE FROM octree_parts WHERE asset_ref=?", (asset_ref,))
                    session._store.db.execute("DELETE FROM assets WHERE id=?", (asset_ref,))
            _, raw = request(server, "GET", "/api/documents/default/file")
            status, result = request(server, "POST", "/api/documents/import", raw)
            self.assertEqual(status, 400, result)
            self.assertIn("unknown asset_ref", result["error"])
            self.assertEqual(len(server.documents.catalog()["documents"]), 1)
