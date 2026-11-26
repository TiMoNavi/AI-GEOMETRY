import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from threading import Thread

from angrid.server import create_server


class LocalToolServiceTests(unittest.TestCase):
    def setUp(self):
        self.server = create_server()
        thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, body=None, headers=None):
        client = HTTPConnection(*self.server.server_address, timeout=5)
        try:
            client.request(method, path, body=body, headers=headers or {})
            response = client.getresponse()
            return response.status, json.loads(response.read())
        finally:
            client.close()

    def call(self, tool, args, **options):
        request = {"tool": tool, "args": args, **options}
        status, response = self.request("POST", "/api/tools/call", json.dumps(request),
                                        {"Content-Type": "application/json"})
        self.assertEqual(status, 200)
        return response

    def test_clients_share_one_revision_guarded_history(self):
        status, catalog = self.request("GET", "/api/tools")
        self.assertEqual(status, 200)
        definitions = {tool["name"]: tool for tool in catalog["tools"]}
        for name, effect in [("history_undo", "session_write"), ("translate", "world_write"),
                             ("history_read", "read")]:
            self.assertEqual(definitions[name]["tool_version"], 1)
            self.assertEqual(definitions[name]["effect"], effect)
            self.assertEqual(definitions[name]["annotations"]["readOnlyHint"], effect == "read")
        initial = self.call("history_read", {"limit": 0})["state"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            calls = [pool.submit(self.call, "history_undo", {}, expected_revision=initial["revision"])
                     for _ in range(2)]
        self.assertEqual(sorted(call.result()["status"] for call in calls), ["failed", "ok"])
        state = self.call("history_read", {"limit": 0})["state"]
        self.assertEqual(state["head"], initial["head"] - 1)
        self.assertTrue(state["can_redo"])
        restored = self.call("history_redo", {}, expected_revision=state["revision"])["state"]
        for field in ("head", "world_version", "selection"):
            self.assertEqual(restored[field], initial[field])

    def test_rejected_requests_leave_the_session_untouched(self):
        request = json.dumps({"tool": "history_undo", "args": {}})
        for headers, expected in [
            ({"Content-Type": "text/plain"}, 415),
            ({"Content-Type": "application/json", "Origin": "https://example.org"}, 403),
            ({"Content-Type": "application/json", "Host": "example.org"}, 403),
        ]:
            with self.subTest(headers=headers):
                status, error = self.request("POST", "/api/tools/call", request, headers)
                self.assertEqual(status, expected)
                self.assertEqual(error["status"], "failed")
        bad_json = '{"tool":"history_undo","args":{"steps":NaN}}'
        status, _ = self.request("POST", "/api/tools/call", bad_json,
                                 {"Content-Type": "application/json"})
        self.assertEqual(status, 400)
        for field, value in [("branch", None), ("branch", " "), ("call_id", ""), ("call_id", 1), ("session_id", " "),
                             ("tool_version", 0), ("tool_version", True), ("tool_version", "1")]:
            with self.subTest(field=field, value=value):
                envelope = {"tool": "history_undo", "args": {}, "expected_revision": 0, field: value}
                status, error = self.request("POST", "/api/tools/call", json.dumps(envelope),
                                             {"Content-Type": "application/json"})
                self.assertEqual(status, 400)
                self.assertEqual(error["status"], "failed")
        self.assertEqual(self.call("history_read", {"limit": 0})["state"]["revision"], 0)
