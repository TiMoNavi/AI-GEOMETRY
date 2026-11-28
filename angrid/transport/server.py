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
from ..agent import AgentRuntime
from ..application.documents import BLOCK, Documents
from ..application.session import Session
from ..protocol.tools import TOOL_REGISTRY, tool_definitions
from ..core.errors import WorldError
from ..core.world import read_json


ROOT = Path(__file__).resolve().parents[2]
DEMO = ROOT / "examples" / "m1" / "three_steps.json"
DEFAULT_DB = ROOT / ".angrid" / "geometry-workbench.sqlite3"
LOCAL_HOST = re.compile(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]+)?", re.I)
CALL_FIELDS = {"tool", "args", "source_message", "expected_revision", "tool_version", "call_id", "branch", "session_id",
               "owner_id", "activity_kind", "activity_group_id"}


def finite_float(literal):
    number = float(literal)
    if not math.isfinite(number):
        raise ValueError("expected a finite JSON number")
    return number


class ToolHandler(BaseHTTPRequestHandler):
    def reply(self, status, value):
        execution_id = None
        if getattr(self, "call", None) is not None:
            call = self.call
            self.call = None
            execution_id = call.row_id
            try:
                value = call.finish(value, status)
            except sqlite3.Error:
                status = 500
                value = {"status": "failed", "error_code": "storage_error", "error": "无法保存调用回放事件。"}
                call.finish(value, status)
        data = json.dumps(value, allow_nan=False).encode("utf-8")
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
        agent_match = re.fullmatch(r"/api/documents/(default|[0-9a-f]{32})/agent", self.path)
        if agent_match:
            doc_id = agent_match.group(1)
            try:
                self.server.documents.get(doc_id)
                self.reply(200, self.server.agent.get_state(doc_id))
            except KeyError:
                self.fail(404, "unknown document")
            return
        doc_id, route = self.document_route()
        if route is None:
            return
        if route == "tools":
            self.reply(200, {"tools": tool_definitions()})
        elif route == "calls":
            self.read_calls(doc_id)
        elif route == "agent/replay":
            try:
                pairs = parse_qsl(urlsplit(self.path).query, strict_parsing=True,
                                  keep_blank_values=True, max_num_fields=102)
                params = {}
                trace_ids = []
                for key, value in pairs:
                    if key == "trace_id":
                        trace_ids.append(value)
                    elif key in params:
                        raise ValueError("duplicate replay cursor")
                    else:
                        params[key] = value
                after = int(params.get("after", 0))
                limit = int(params.get("limit", 200))
                if (set(params) - {"after", "limit"} or len(trace_ids) > 100 or
                        after < 0 or after >= 2**63 or not 1 <= limit <= 500 or
                        any(correlation_id(trace_id) is None for trace_id in trace_ids) or
                        len(set(trace_ids)) != len(trace_ids)):
                    raise ValueError("invalid replay trace_id")
            except ValueError as exc:
                self.fail(400, str(exc))
                return
            self.reply(200, self.server.agent.replay_notes(doc_id, tuple(trace_ids), after=after, limit=limit))
        elif route.startswith("calls/"):
            self.read_events(doc_id, route.split("/")[1])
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
        if path in ("/api/tools", "/api/tools/call", "/api/calls") or re.fullmatch(r"/api/calls/[0-9]+/events", path):
            return "default", path[len("/api/"):]
        match = re.fullmatch(r"/api/documents/(default|[0-9a-f]{32})/(tools(?:/call)?|file|agent/replay|calls(?:/[0-9]+/events)?)", path)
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

    def read_events(self, doc_id, call_id):
        try:
            pairs = parse_qsl(urlsplit(self.path).query, keep_blank_values=True, strict_parsing=True,
                              max_num_fields=2)
            params = dict(pairs)
            if len(params) != len(pairs) or set(params) - {"offset", "limit"}:
                raise ValueError("invalid event page parameters")
            row_id = int(call_id)
            offset = int(params.get("offset", 0))
            limit = int(params.get("limit", 128))
            if not (0 < row_id < 2**63 and 0 <= offset < 2**63 and 1 <= limit <= 512):
                raise ValueError("invalid event page limit or offset")
        except ValueError as exc:
            self.fail(400, str(exc))
            return
        page = self.server.calls.event_page(doc_id, row_id, offset, limit)
        if page is None:
            self.fail(404, "no recorded operation events for this call")
        else:
            self.reply(200, page)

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
                                        "motion-check-rotation", "model-export-geometry")):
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
        agent_match = re.fullmatch(r"/api/documents/(default|[0-9a-f]{32})/agent(?:/(cancel|settings))?", self.path)
        lease_match = re.fullmatch(r"/api/documents/(default|[0-9a-f]{32})/lease", self.path)
        leasing = lease_match is not None
        if leasing:
            doc_id = lease_match.group(1)
            try:
                self.server.documents.get(doc_id)
            except KeyError:
                self.fail(404, "unknown document")
                return
        elif agent_match:
            doc_id = agent_match.group(1)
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
            self.server.agent.provision(doc["id"])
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
        if agent_match:
            action = agent_match.group(2)
            try:
                if action == "cancel":
                    if request != {}:
                        raise ValueError("cancel does not accept arguments")
                    self.reply(200, self.server.agent.cancel(doc_id))
                elif action == "settings":
                    if not isinstance(request, dict) or set(request) != {"project_settings"} \
                            or not isinstance(request["project_settings"], dict):
                        raise ValueError("expected project_settings")
                    settings = self.server.agent.update_project_settings(doc_id, request["project_settings"])
                    self.reply(200, {"project_settings": settings})
                else:
                    if not isinstance(request, dict) or set(request) != {"message"}:
                        raise ValueError("expected an AI message")
                    state = self.server.agent.send(doc_id, request["message"])
                    self.reply(202, state)
            except ValueError as exc:
                self.fail(400, str(exc))
            except Exception:
                logging.exception("Agent request failed for document %s", doc_id)
                self.fail(500, "无法处理 AI 会话请求")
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
            self.server.agent.provision(doc["id"])
            self.reply(201, {"document": doc})
            return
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
            settings = self.server.agent.project_settings(doc_id)
            args = request["args"]
            if request["tool"] == "import_model":
                voxel_size = args.setdefault("voxel_size_m", settings["import_voxel_size_m"])
                if (isinstance(voxel_size, bool) or not isinstance(voxel_size, (int, float))
                        or not math.isfinite(voxel_size)
                        or voxel_size < settings["minimum_cell_size_m"]):
                    raise WorldError("模型导入格宽不能小于本工程设置的最小计算格宽")
                refinement = args.get("local_refinement")
                regions = refinement.get("regions", []) if isinstance(refinement, dict) else []
                for items, key in ((regions, "target_cell_size_m"), (args.get("projection_grids"), "pitch_m")):
                    for item in items if isinstance(items, list) else ():
                        pitch = item.get(key) if isinstance(item, dict) else None
                        if isinstance(pitch, (int, float)) and pitch < settings["minimum_cell_size_m"]:
                            raise WorldError("局部导入格宽不能小于本工程设置的最小计算格宽")
            elif request["tool"] == "geometry-measure-cell-opening-distance":
                pitch = args.get("indexed_grid_pitch_m")
                if isinstance(pitch, (int, float)) and pitch < settings["minimum_cell_size_m"]:
                    raise WorldError("按需投影格宽不能小于本工程设置的最小计算格宽")
            elif request["tool"] == "geometry-refine-region":
                target_size = args.get("target_cell_size_m")
                if (isinstance(target_size, (int, float)) and not isinstance(target_size, bool)
                        and math.isfinite(target_size)
                        and target_size < settings["minimum_cell_size_m"]):
                    raise WorldError("目标细化格宽不能小于本工程设置的最小计算格宽")
            self.call = self.begin_call(doc_id, request)
            request.pop("activity_kind", None)
            request.pop("activity_group_id", None)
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
                                          observe=self.call.stage if self.call else None,
                                          progress=self.call.progress if self.call else None)
            if (request["tool"] in {"create_project", "branch_project"}
                    and response.get("status") == "ok"):
                created_id = response.get("result", {}).get("document", {}).get("id")
                if isinstance(created_id, str):
                    self.server.agent.provision(created_id)
        except WorldError as exc:
            self.fail(400, str(exc))
            return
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
        if hasattr(self, "agent"):
            self.agent.close()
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
        server.agent = AgentRuntime(server.documents.directory, server.server_port)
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
        from ..geometry.assets.source_mesh import prepare_importer_runtime
        from ..core.errors import WorldError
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
