"""Same-origin document and geometry tool interfaces for the local workbench."""

import json
import logging
import math
import os
import re
import sqlite3
import sys
from shutil import copyfileobj
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qsl, quote, urlsplit

from .call_log import CallLog, correlation_id
from .documents import BLOCK, Documents
from .history import Session, tool_definitions
from .tools import TOOL_REGISTRY
from .world import WorldError, read_json


ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "examples" / "m1" / "three_steps.json"
DEFAULT_DB = ROOT / ".angrid" / "geometry-workbench.sqlite3"
LOCAL_HOST = re.compile(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]+)?", re.I)
CALL_FIELDS = {"tool", "args", "source_message", "expected_revision", "tool_version", "call_id", "branch", "session_id", "owner_id"}


def finite_float(literal):
    number = float(literal)
    if not math.isfinite(number):
        raise ValueError("expected a finite JSON number")
    return number


class ToolHandler(BaseHTTPRequestHandler):
    def reply(self, status, value):
        data = json.dumps(value, allow_nan=False).encode("utf-8")
        execution_id = None
        if getattr(self, "call", None) is not None:
            execution_id = self.call.row_id
            self.call.finish(value, status)
            self.call = None
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if execution_id is not None:
            self.send_header("X-AnGrid-Execution-Id", str(execution_id))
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
        if self.path == "/api/documents":
            self.reply(200, self.server.documents.catalog())
            return
        doc_id, route = self.document_route()
        if route is None:
            return
        if route == "tools":
            self.reply(200, {"tools": tool_definitions()})
        elif route == "calls":
            self.read_calls(doc_id)
        elif route == "file":
            name = self.server.documents.get(doc_id).name
            with self.server.documents.export_file(doc_id) as path, path.open("rb") as stream:
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(name + ".angrid", safe=""))
                self.send_header("Content-Length", str(path.stat().st_size))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                copyfileobj(stream, self.wfile, length=BLOCK)
        else:
            self.fail(404, "unknown endpoint")

    def document_route(self):
        path = self.path.partition("?")[0]
        if path in ("/api/tools", "/api/tools/call", "/api/calls"):
            return "default", path[len("/api/"):]
        match = re.fullmatch(r"/api/documents/(default|[0-9a-f]{32})/(tools(?:/call)?|file|calls)", path)
        if match:
            doc_id, route = match.groups()
            try:
                self.server.documents.get(doc_id)
                return doc_id, route
            except KeyError:
                self.fail(404, "unknown document")
        else:
            self.fail(404, "unknown endpoint")
        return None, None

    def read_calls(self, doc_id):
        try:
            pairs = parse_qsl(urlsplit(self.path).query, keep_blank_values=True, strict_parsing=True,
                              max_num_fields=6)
            params = dict(pairs)
            if (len(params) == len(pairs) and set(params) == {"scene", "branch", "step"}
                    and params["scene"] == "rotation"):
                step = int(params["step"])
                if not params["branch"] or not 0 <= step < 2**63:
                    raise ValueError("invalid rotation snapshot")
                self.reply(200, self.server.calls.latest_rotation(doc_id, params["branch"], step))
                return
            if len(params) != len(pairs) or set(params) - {"before", "after", "order", "limit", "trace_id", "id"}:
                raise ValueError("invalid call list parameters")
            order = params.get("order", "desc")
            if order not in ("asc", "desc"):
                raise ValueError("invalid call list order")
            if (order == "asc" and "before" in params) or (order == "desc" and "after" in params):
                raise ValueError("use before for descending or after for ascending order")
            key = "after" if order == "asc" else "before"
            boundary = int(params[key]) if key in params else None
            row_id = int(params["id"]) if "id" in params else None
            limit = int(params.get("limit", 30))
            if not 1 <= limit <= 100 or any(v is not None and not 0 <= v < 2**63 for v in (row_id, boundary)):
                raise ValueError("invalid call list limit or cursor")
            trace_id = params.get("trace_id")
            if trace_id is not None and correlation_id(trace_id) is None:
                raise ValueError("invalid trace_id")
        except ValueError as exc:
            self.fail(400, str(exc))
            return
        self.reply(200, self.server.calls.page(doc_id, limit=limit, order=order, boundary=boundary,
                                                trace_id=trace_id, row_id=row_id))

    def begin_call(self, doc_id, request):
        # Local origin and editor lease are checked independently of these display labels.
        client = self.headers.get("X-AnGrid-Client")
        if self.headers.get("Origin") is not None or client == "browser" or "owner_id" in request:
            source = "browser"
        else:
            source = "mcp" if client == "mcp" else "http"
        if (source == "browser" and self.headers.get("X-AnGrid-Background") == "sync"
                and request["tool"] in ("history_read", "state_read", "read_geometry_asset", "project-list-findings",
                                        "motion-check-rotation")):
            return None
        return self.server.calls.start(doc_id, request, source,
                                       correlation_id(self.headers.get("X-AnGrid-Trace-Id")),
                                       correlation_id(self.headers.get("X-AnGrid-Client-Id")))

    def do_POST(self):
        self.call = None
        if not self.local_request():
            return
        importing = self.path == "/api/documents/import"
        creating = self.path == "/api/documents"
        lease_match = re.fullmatch(r"/api/documents/(default|[0-9a-f]{32})/lease", self.path)
        leasing = lease_match is not None
        if leasing:
            doc_id = lease_match.group(1)
            try:
                self.server.documents.get(doc_id)
            except KeyError:
                self.fail(404, "unknown document")
                return
        elif not (importing or creating):
            doc_id, route = self.document_route()
            if route != "tools/call":
                if route:
                    self.fail(404, "unknown endpoint")
                return
        content_type = "application/octet-stream" if importing else "application/json"
        if self.headers.get_content_type() != content_type:
            self.fail(415, f"expected {content_type}")
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
            if length < 0:
                raise ValueError()
        except ValueError:
            self.fail(411, "expected a non-negative Content-Length")
            return
        if importing:
            try:
                doc = self.server.documents.import_file(self.rfile, length)
            except WorldError as exc:
                self.fail(400, str(exc))
                return
            self.reply(201, {"document": doc})
            return
        try:
            request = json.loads(self.rfile.read(length).decode("utf-8"),
                                 parse_float=finite_float, parse_constant=finite_float)
        except (ValueError, RecursionError):
            self.fail(400, "invalid JSON request")
            return
        if leasing:
            if (not isinstance(request, dict) or set(request) != {"owner_id", "action"}
                    or not isinstance(request["owner_id"], str) or not request["owner_id"].strip()
                    or len(request["owner_id"]) > 120
                    or request["action"] not in ("acquire", "renew", "release")):
                self.fail(400, "invalid editor lease request")
                return
            owner_id = request["owner_id"]
            action = request["action"]
            if action == "acquire":
                if not self.server.documents.acquire_editor(doc_id, owner_id):
                    self.reply(423, {"status": "failed", "error_code": "document_in_use",
                                     "error": "该工程正在另一个页面中编辑。"})
                    return
            elif action == "renew":
                if not self.server.documents.renew_editor(doc_id, owner_id):
                    self.reply(409, {"status": "failed", "error_code": "editor_lease_lost",
                                     "error": "工程编辑占用已失效。"})
                    return
            else:
                self.server.documents.release_editor(doc_id, owner_id)
            self.reply(200, {"status": "ok"})
            return
        if creating:
            if not isinstance(request, dict) or set(request) != {"name"}:
                self.fail(400, "expected a document name")
                return
            try:
                doc = self.server.documents.create(request["name"])
            except WorldError as exc:
                self.fail(400, str(exc))
                return
            self.reply(201, {"document": doc})
            return
        if isinstance(request, dict) and isinstance(request.get("tool"), str):
            self.call = self.begin_call(doc_id, request)
        if (not isinstance(request, dict) or not isinstance(request.get("tool"), str)
                or not isinstance(request.get("args"), dict)
                or set(request) - CALL_FIELDS
                or ("source_message" in request and not isinstance(request["source_message"], str))
                or ("expected_revision" in request and type(request["expected_revision"]) is not int)):
            self.fail(400, "invalid tool request envelope")
            return
        for field in ("call_id", "branch", "session_id", "owner_id"):
            if field in request and (not isinstance(request[field], str) or not request[field].strip()):
                self.fail(400, f"{field} must be a non-empty string")
                return
        if "owner_id" in request and len(request["owner_id"]) > 120:
            self.fail(400, "owner_id is too long")
            return
        if "tool_version" in request and (type(request["tool_version"]) is not int or request["tool_version"] < 1):
            self.fail(400, "tool_version must be a positive integer")
            return
        try:
            owner_id = request.get("owner_id")
            entry = TOOL_REGISTRY.get(request["tool"])
            if (self.headers.get("Origin") is not None and not (entry and entry.read_only)
                    and not self.server.documents.browser_editor_allowed(doc_id, owner_id)):
                if owner_id is None:
                    self.reply(423, {"status": "failed", "error_code": "document_in_use",
                                     "error": "该工程正在另一个页面中编辑。"})
                else:
                    self.reply(409, {"status": "failed", "error_code": "editor_lease_lost",
                                     "error": "工程编辑占用已失效，请重新打开工程。"})
                return
            request.pop("owner_id", None)
            with self.server.documents.use(doc_id) as session:
                if entry is not None and entry.scope == "workspace":
                    def workspace_handler(tool, args, call_id, request_key):
                        return self.server.documents.workspace_tool(
                            doc_id, session, tool, args, call_id, request_key)
                else:
                    workspace_handler = None
                response = session.invoke(**request, workspace_handler=workspace_handler,
                                          observe=self.call.stage if self.call else None)
        except sqlite3.DatabaseError as exc:
            self.reply(500, {"status": "failed", "error_code": "storage_error", "error": str(exc)})
            return
        except Exception:
            logging.exception("Tool handler failed for %s", request["tool"])
            self.reply(500, {"status": "failed", "error_code": "internal_error",
                             "error": "The tool handler raised an unexpected error."})
            return
        self.reply(200, response)

    def log_request(self, code="-", size="-"):
        if code != 200:
            super().log_request(code, size)


class SessionServer(ThreadingHTTPServer):
    daemon_threads = False

    def server_close(self):
        super().server_close()
        if hasattr(self, "calls"):
            self.calls.close()
        if hasattr(self, "documents"):
            self.documents.close()
        elif hasattr(self, "session"):
            self.session.close()


def create_server(record=None, port=0, *, db_path=None):
    server = SessionServer(("127.0.0.1", port), ToolHandler)
    try:
        if db_path is not None and str(db_path) != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        seed = (lambda: read_json(DEMO)) if record is None else record
        server.session = Session.from_record(seed, db_path=db_path)
        server.documents = Documents(server.session, db_path)
        server.calls = CallLog(server.documents.directory / "calls.sqlite3")
    except BaseException:
        server.server_close()
        raise
    return server


def serve(record_path, port, watch_stdin=False, db_path=None):
    if not 0 <= port <= 65535:
        raise ValueError("port must be between 0 and 65535")
    if db_path is None:
        db_path = os.environ.get("ANGRID_DB") or (
            str(record_path) + ".angrid.sqlite3" if record_path else DEFAULT_DB)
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
