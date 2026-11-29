"""Same-origin document and geometry tool interfaces for the local workbench."""

import json
import hashlib
import logging
import math
import os
import re
import sqlite3
import sys
from shutil import copyfileobj
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock, Thread
from urllib.parse import parse_qsl, quote, unquote, urlsplit

from .call_log import CallLog, correlation_id
from .review_asset import verified_component_page
from ..agent import AgentRuntime
from ..agent.task_briefs import BriefConflict, TaskBriefs
from ..agent.task_inputs import MAX_ATTACHMENT_BYTES, prepare_task_inputs, solution_guidance
from ..application.documents import BLOCK, Documents
from ..persistence.document_format import valid_name
from ..importers.gltf import project_model_attachment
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
        export = re.fullmatch(r"/api/documents/(default|[0-9a-f]{32})/verified-exports/([0-9a-f]{32})/([^/?#]+)",
                              urlsplit(self.path).path)
        if export:
            self.read_verified_export(export[1], export[2], unquote(export[3]))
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
        elif route == "task-brief":
            self.reply(200, self.server.briefs.get(doc_id))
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
        elif route.endswith("/asset-page"):
            self.read_asset_page(doc_id, route.split("/")[1])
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

    def read_verified_export(self, doc_id, run_id, filename):
        from ..agent.verified_exports import verified_export_path

        try:
            self.server.documents.get(doc_id)
            record = self.server.agent.published_export(doc_id, run_id, filename)
            if record is None:
                raise FileNotFoundError()
            path = verified_export_path(self.server.documents, doc_id, run_id, filename)
            with path.open("rb") as stream:
                digest = hashlib.sha256()
                for block in iter(lambda: stream.read(BLOCK), b""):
                    digest.update(block)
                if digest.hexdigest() != record["sha256"]:
                    self.fail(409, "文件与验收时的内容不一致")
                    return
                stream.seek(0)
                self.send_response(200)
                self.send_header("Content-Type", "model/gltf-binary")
                self.send_header("Content-Length", str(record["byte_length"]))
                self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(filename, safe=""))
                self.end_headers()
                copyfileobj(stream, self.wfile, length=BLOCK)
        except (FileNotFoundError, KeyError, ValueError):
            self.fail(404, "本工程没有这份已通过验收的导出文件")

    def document_route(self):
        path = self.path.partition("?")[0]
        tools = r"tools(?:/call|/working-copy/[0-9a-f]{32}/call)?"
        calls = r"calls(?:/[0-9]+/(?:events|asset-page))?"
        if re.fullmatch(fr"/api/({tools}|{calls})", path):
            return "default", path[len("/api/"):]
        match = re.fullmatch(fr"/api/documents/(default|[0-9a-f]{{32}})/({tools}|file|task-brief|agent/replay|{calls})", path)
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

    def read_asset_page(self, doc_id, call_id):
        if len(call_id) > 19 or not 0 < int(call_id) < 2**63 or urlsplit(self.path).query:
            self.fail(400, "invalid asset page request")
            return
        calls = self.server.calls.page(doc_id, limit=1, order="asc", row_id=int(call_id))["calls"]
        if calls:
            try:
                with self.server.documents.use(doc_id) as session:
                    page = verified_component_page(calls[0], session)
            except WorldError as exc:
                self.fail(409, str(exc))
                return
            if page is not None:
                self.reply(200, {"asset_geometry": page})
                return
        self.fail(404, "没有可按原资产核验的历史几何页")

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

    def initialize_task_brief(self, doc_id, request):
        if not isinstance(request, dict) or set(request) - {"task_statement", "task_constraints", "task_attachments", "solution_guidance"}:
            raise ValueError("请提交题面、补充限制或附件")
        state = self.server.agent.get_state(doc_id)
        if state["status"] == "running":
            raise ValueError("请等当前 AI 会话结束后再提交原题")
        packet = prepare_task_inputs(request)
        self.server.briefs.create(doc_id, *packet, prior_thread_id=state.get("thread_id"),
                                  solution_guidance=solution_guidance(request))
        self.server.briefs.start(doc_id)
        return state, self.server.briefs.get(doc_id)

    def do_POST(self):
        self.call = None
        if not self.local_request():
            return
        importing = self.path == "/api/documents/import"
        creating = self.path == "/api/documents"
        route = None
        copy_id = None
        agent_match = re.fullmatch(r"/api/documents/(default|[0-9a-f]{32})/agent(?:/(cancel|settings|retry-verification))?", self.path)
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
            if route and route.startswith("tools/working-copy/"):
                copy_id = route.split("/")[2]
                route = "tools/call"
            if route not in ("tools/call", "task-brief"):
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
        if (creating or route == "task-brief") and length > 4 * MAX_ATTACHMENT_BYTES // 3 + 1024 * 1024:
            self.fail(413, "附件合计不能超过 32 MiB")
            return
        try:
            request = json.loads(self.rfile.read(length).decode("utf-8"),
                                 parse_float=finite_float, parse_constant=finite_float)
        except (ValueError, RecursionError):
            self.fail(400, "invalid JSON request")
            return
        if route == "task-brief":
            try:
                with self.server.task_dispatch_lock:
                    if request == {}:
                        self.server.briefs.start(doc_id)
                    elif isinstance(request, dict) and set(request) == {"expected_version"}:
                        self.server.briefs.start(doc_id, revision=request)
                    elif isinstance(request, dict) and set(request) == {"clarification", "expected_version"}:
                        session = self.server.agent.get_state(doc_id)
                        if session["status"] == "running":
                            raise BriefConflict("解题或验收正在进行，完成后可重新理解")
                        self.server.briefs.start(doc_id, revision=request, prior_thread_id=session.get("thread_id"))
                    else:
                        self.initialize_task_brief(doc_id, request)
                    brief = self.server.briefs.get(doc_id)
                self.reply(202, brief)
            except BriefConflict as exc:
                self.fail(409, str(exc))
            except ValueError as exc:
                self.fail(400, str(exc))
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
                elif action == "retry-verification":
                    if not isinstance(request, dict) or set(request) - {"run_id", "retry_id"}:
                        raise ValueError("验收重试参数无效")
                    if "retry_id" in request and "run_id" not in request:
                        raise ValueError("验收重试需要原运行编号")
                    if any(not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{32}", value)
                           for value in request.values()):
                        raise ValueError("运行编号和重试编号须为 32 位小写十六进制")
                    with self.server.task_dispatch_lock:
                        brief = self.server.briefs.get(doc_id, for_solver=True)
                        try:
                            state = self.server.agent.retry_verification(doc_id, task_brief=brief,
                                        expected_run_id=request.get("run_id"), retry_id=request.get("retry_id"))
                        except ValueError as exc:
                            raise BriefConflict(str(exc)) from exc
                    self.reply(202, state)
                elif action == "settings":
                    if not isinstance(request, dict) or set(request) != {"project_settings"} \
                            or not isinstance(request["project_settings"], dict):
                        raise ValueError("expected project_settings")
                    settings = self.server.agent.update_project_settings(doc_id, request["project_settings"])
                    self.reply(200, {"project_settings": settings})
                else:
                    if (not isinstance(request, dict) or "message" not in request
                            or set(request) - {"message", "expected_version", "skip_review"}
                            or type(request.get("skip_review", False)) is not bool):
                        raise ValueError("expected an AI message")
                    with self.server.task_dispatch_lock:
                        brief = self.server.briefs.get(doc_id, for_solver=True)
                        if "expected_version" in request:
                            if type(request["expected_version"]) is not int or request["expected_version"] < 1:
                                raise ValueError("拆题版本号无效")
                            if request["expected_version"] != brief.get("brief_version"):
                                raise BriefConflict("拆题清单版本已改变，请刷新后重试")
                        if brief["status"] == "ready":
                            options = {"skip_review": True} if request.get("skip_review") else {}
                            state = self.server.agent.send(doc_id, request["message"], task_brief=brief, **options)
                        elif request.get("skip_review"):
                            raise BriefConflict("请先完成本工程的独立拆题")
                        elif brief["status"] == "none":
                            state, brief = self.initialize_task_brief(doc_id, {"task_statement": request["message"]})
                            state["task_brief"] = brief
                        else:
                            raise BriefConflict("请等拆题完成；上次失败时可先重试拆题")
                    self.reply(202, state)
            except BriefConflict as exc:
                self.fail(409, str(exc))
            except ValueError as exc:
                self.fail(400, str(exc))
            except Exception:
                logging.exception("Agent request failed for document %s", doc_id)
                self.fail(500, "无法处理 AI 会话请求")
            return
        if creating:
            if (not isinstance(request, dict) or "name" not in request
                    or set(request) - {"name", "task_statement", "task_constraints", "task_attachments", "solution_guidance"}):
                self.fail(400, "expected a document name")
                return
            try:
                name = valid_name(request["name"])
                if set(request) == {"name"}:
                    doc = self.server.documents.create(name)
                else:
                    packet = prepare_task_inputs(request)
                    doc = self.server.documents.create(name, task=packet, solution_guidance=solution_guidance(request))
                    self.server.briefs.start(doc["id"])
            except (ValueError, WorldError) as exc:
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
            args = request["args"]
            if copy_id is not None:
                client_id = correlation_id(self.headers.get("X-AnGrid-Client-Id"))
                if (self.headers.get("Origin") is not None or self.headers.get("X-AnGrid-Client") != "mcp"
                        or not client_id):
                    self.fail(403, "invalid MCP working copy")
                    return
                traces = ()
                if self.headers.get("X-AnGrid-Project-Turn") == "1":
                    trace = correlation_id(self.headers.get("X-AnGrid-Trace-Id"))
                    if trace:
                        traces = (trace,)
                        prior = self.server.agent.prior_attempt_trace(doc_id, trace)
                        if prior:
                            traces = (trace, prior)
                if copy_id == doc_id or not self.server.calls.owns_working_copy(doc_id, copy_id, client_id, traces):
                    self.fail(403, "working_copy_id must identify a branch_project copy made in this connection or solver run")
                    return
                doc_id = copy_id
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
                token = None
                source = args.get("source_path")
                if request["tool"] == "import_model" and isinstance(source, str) and source.startswith("attachment:"):
                    try:
                        path = self.server.briefs.model_path(doc_id, source.removeprefix("attachment:"))
                    except ValueError as exc:
                        raise WorldError(str(exc)) from exc
                    token = project_model_attachment.set((source, path))
                try:
                    response = session.invoke(**request, workspace_handler=workspace_handler,
                                              observe=self.call.stage if self.call else None,
                                              progress=self.call.progress if self.call else None)
                finally:
                    if token is not None:
                        project_model_attachment.reset(token)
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
        self.reply(400 if response.get("error_code") == "project_precision" else 200, response)

    def log_request(self, code="-", size="-"):
        if code != 200:
            super().log_request(code, size)


class SessionServer(ThreadingHTTPServer):
    daemon_threads = False

    def server_close(self):
        super().server_close()
        if hasattr(self, "agent"):
            self.agent.close()
        if hasattr(self, "briefs"):
            self.briefs.close()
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
        server.documents.evidence_lookup = server.calls.evidence_summaries
        server.agent = AgentRuntime(server.documents.directory, server.server_port,
                                    documents=server.documents, calls=server.calls)
        # Keep selection of a brief and launch of the corresponding worker atomic with respect to revisions.
        server.task_dispatch_lock = Lock()
        server.briefs = TaskBriefs(server.documents, server.agent.config_path)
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
