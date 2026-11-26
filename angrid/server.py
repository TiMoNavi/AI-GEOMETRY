"""Same-origin HTTP interface for one local AnGrid session."""

import json
import math
import os
import re
import sqlite3
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

from .history import Session, tool_definitions
from .world import read_json


DEMO = Path(__file__).resolve().parents[1] / "examples" / "m1" / "three_steps.json"
LOCAL_HOST = re.compile(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]+)?", re.I)
CALL_FIELDS = {"tool", "args", "source_message", "expected_revision", "tool_version", "call_id", "branch", "session_id"}


def finite_float(literal):
    number = float(literal)
    if not math.isfinite(number):
        raise ValueError("expected a finite JSON number")
    return number


class ToolHandler(BaseHTTPRequestHandler):
    def reply(self, status, value):
        data = json.dumps(value, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def fail(self, status, message):
        self.reply(status, {"status": "failed", "error": message})

    def local_request(self):
        # The Vite proxy preserves the browser's Host and Origin.
        host = self.headers.get("Host", "").lower()
        origin = self.headers.get("Origin")
        if not LOCAL_HOST.fullmatch(host):
            self.fail(403, "a loopback Host is required")
            return False
        if (self.headers.get("Sec-Fetch-Site") == "cross-site" or
                (origin is not None and origin.lower() not in ("http://" + host, "https://" + host))):
            self.fail(403, "a same-origin request is required")
            return False
        return True

    def do_GET(self):
        if not self.local_request():
            return
        if self.path != "/api/tools":
            self.fail(404, "unknown endpoint")
            return
        self.reply(200, {"tools": tool_definitions()})

    def do_POST(self):
        if not self.local_request():
            return
        if self.path != "/api/tools/call":
            self.fail(404, "unknown endpoint")
            return
        if self.headers.get_content_type() != "application/json":
            self.fail(415, "expected application/json")
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
            if length < 0:
                raise ValueError()
        except ValueError:
            self.fail(411, "expected a non-negative Content-Length")
            return
        try:
            request = json.loads(self.rfile.read(length).decode("utf-8"),
                                 parse_float=finite_float, parse_constant=finite_float)
        except (ValueError, RecursionError):
            self.fail(400, "invalid JSON request")
            return
        if (not isinstance(request, dict) or not isinstance(request.get("tool"), str)
                or not isinstance(request.get("args"), dict)
                or set(request) - CALL_FIELDS
                or ("source_message" in request and not isinstance(request["source_message"], str))
                or ("expected_revision" in request and type(request["expected_revision"]) is not int)):
            self.fail(400, "invalid tool request envelope")
            return
        for field in ("call_id", "branch", "session_id"):
            if field in request and (not isinstance(request[field], str) or not request[field].strip()):
                self.fail(400, f"{field} must be a non-empty string")
                return
        if "tool_version" in request and (type(request["tool_version"]) is not int or request["tool_version"] < 1):
            self.fail(400, "tool_version must be a positive integer")
            return
        try:
            response = self.server.session.invoke(**request)
        except sqlite3.DatabaseError as exc:
            self.reply(500, {"status": "failed", "error_code": "storage_error", "error": str(exc)})
            return
        self.reply(200, response)

    def log_request(self, code="-", size="-"):
        if code != 200:
            super().log_request(code, size)


class SessionServer(ThreadingHTTPServer):
    daemon_threads = False

    def server_close(self):
        super().server_close()
        if hasattr(self, "session"):
            self.session.close()


def create_server(record=None, port=0, *, db_path=None):
    server = SessionServer(("127.0.0.1", port), ToolHandler)
    try:
        if db_path is not None and str(db_path) != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        seed = (lambda: read_json(DEMO)) if record is None else record
        server.session = Session.from_record(seed, db_path=db_path)
    except BaseException:
        server.server_close()
        raise
    return server


def serve(record_path, port, watch_stdin=False, db_path=None):
    if not 0 <= port <= 65535:
        raise ValueError("port must be between 0 and 65535")
    if db_path is None:
        db_path = os.environ.get("ANGRID_DB") or (
            str(record_path) + ".angrid.sqlite3" if record_path else ".angrid/workbench.sqlite3")
    record = (lambda: read_json(record_path)) if record_path else None
    if os.name == "nt" and watch_stdin:
        # Windows native extensions can block on CRT stdio initialization if the
        # parent-pipe watcher is already reading stdin. Load them on the main thread.
        from .importers import prepare_importer_runtime
        from .world import WorldError
        try:
            prepare_importer_runtime()
        except WorldError as exc:
            print(str(exc), file=sys.stderr)
    with create_server(record, port, db_path=db_path) as server:
        if watch_stdin:
            # The parent's pipe closes even if the Vite process exits abruptly.
            def watch_parent():
                sys.stdin.buffer.read()
                server.shutdown()

            Thread(target=watch_parent, daemon=True).start()
        print(f"http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
