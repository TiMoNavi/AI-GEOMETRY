"""Transport for isolated, tool-free planning and verification requests."""

import asyncio
from contextvars import ContextVar
import json
import math
import re
import time


_PROGRESS_INTERVAL_S = 10


class TransientModelError(ValueError):
    """The read-only model request may succeed on a subsequent attempt."""


class ModelRequestTimeout(TransientModelError):
    """The request exceeded a transport or wall-time deadline."""


class IncompleteModelResponse(ValueError):
    """The generated output was incomplete or could not be parsed against its schema."""


class _RequestProgress:
    """One transport attempt. Keep only counts, relative times and caller-supplied labels."""

    def __init__(self, callback, context, attempt, timeout_s):
        self.callback = callback
        self.start = time.monotonic()
        labels = {}
        for key in ("stage", "segment", "request_id"):
            value = (context or {}).get(key)
            if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}", value):
                labels[key] = value
        number = (context or {}).get("attempt")
        if type(number) is int:
            labels["attempt"] = number
        self.fields = dict(context=labels, attempt=attempt, timeout_s=timeout_s, started_at=time.time(),
                           sending_ms=None, body_sent_ms=None, headers_ms=None, first_event_ms=None,
                           first_output_ms=None, last_event_ms=None, last_output_ms=None, last_sse_ms=None,
                           max_sse_gap_ms=None, heartbeat_count=0, event_count=0, output_chars=0, http_status=None,
                           response_format=None)
        self.part_lengths = {}
        self.sending_post_body = False

    def elapsed(self):
        return round((time.monotonic() - self.start) * 1000)

    def emit(self, event, **details):
        if self.callback is None:
            return
        elapsed = self.elapsed()
        if event in ("sending", "body_sent", "headers", "first_event", "first_output"):
            self.fields[event + "_ms"] = elapsed
        if self.fields["response_format"] == "sse" and self.fields["headers_ms"] is not None:
            self.track_sse_gap(elapsed)
        try:
            self.callback({**self.fields, "context": self.fields["context"].copy(),
                           "event": event, "elapsed_ms": elapsed, **details})
        except Exception:
            # An unavailable diagnostic sink must not turn a successful read into a retry.
            pass

    async def transport_event(self, name, info):
        # A proxy tunnel can emit its own CONNECT request before our POST.
        if name in ("http11.send_request_body.started", "http2.send_request_body.started"):
            self.sending_post_body = getattr(info.get("request"), "method", None) == b"POST"
        elif name in ("http11.send_request_body.complete", "http2.send_request_body.complete"):
            if self.sending_post_body and self.fields["body_sent_ms"] is None:
                self.emit("body_sent")
            self.sending_post_body = False

    def track_sse_gap(self, now):
        previous = self.fields["last_sse_ms"]
        if previous is None:
            previous = self.fields["headers_ms"]
        self.fields["max_sse_gap_ms"] = max(self.fields["max_sse_gap_ms"] or 0, now - previous)

    def sse_line(self, line):
        if line.startswith((":", "data:")):
            now = self.elapsed()
            self.track_sse_gap(now)
            self.fields["last_sse_ms"] = now
            if line.startswith(":"):
                self.fields["heartbeat_count"] += 1

    def observe(self, event, *, json_response=False):
        if not isinstance(event, dict):
            return
        kind = "response.completed" if json_response else event.get("type")
        if kind in ("heartbeat", "ping"):
            self.fields["heartbeat_count"] += 1
        if not isinstance(kind, str) or not (kind.startswith("response.") or kind == "error"):
            return
        self.fields["event_count"] += 1
        self.fields["last_event_ms"] = self.elapsed()
        if self.fields["first_event_ms"] is None:
            self.emit("first_event")
        old_count = self.fields["output_chars"]
        if kind in ("response.output_text.delta", "response.output_text.done"):
            key = event.get("output_index", 0), event.get("content_index", 0)
            if not all(type(i) is int for i in key):
                return
            previous = self.part_lengths.get(key, 0)
            delta = event.get("delta")
            text = event.get("text")
            if kind.endswith(".delta") and isinstance(delta, str):
                self.part_lengths[key] = previous + len(delta)
            elif kind.endswith(".done") and isinstance(text, str):
                self.part_lengths[key] = max(previous, len(text))
            self.fields["output_chars"] += self.part_lengths.get(key, previous) - previous
        elif kind == "response.completed":
            response = event if json_response else event.get("response")
            output = response.get("output") if isinstance(response, dict) else None
            if isinstance(output, list):
                length = sum(len(part["text"]) for message in output if isinstance(message, dict)
                             and message.get("type") == "message" and isinstance(message.get("content"), list)
                             for part in message["content"] if isinstance(part, dict)
                             and part.get("type") == "output_text" and isinstance(part.get("text"), str))
                self.fields["output_chars"] = max(old_count, length)
        if self.fields["output_chars"] > old_count:
            self.fields["last_output_ms"] = self.elapsed()
            if self.fields["first_output_ms"] is None:
                self.emit("first_output")


_progress = ContextVar("structured_request_progress", default=None)


async def request_json(config, payload, timeout_s, parse_response):
    # httpx is also used by the project's MCP transport. Import lazily so the
    # workbench can still open existing documents without the AI dependencies.
    try:
        import httpx
    except ImportError:
        raise ValueError("评估代理需要 httpx，请安装工作台 AI 的 MCP 依赖") from None
    url = config.base_url.rstrip("/") + "/responses"
    headers = {"Authorization": "Bearer " + config.api_key, "Accept": "text/event-stream"}
    progress = _progress.get()
    options = {"extensions": {"trace": progress.transport_event}} if progress else {}
    try:
        async with httpx.AsyncClient(timeout=timeout_s, follow_redirects=False) as client:
            async with client.stream("POST", url, headers=headers, json=payload, **options) as response:
                is_json = "application/json" in response.headers.get("content-type", "")
                if progress:
                    progress.fields["http_status"] = response.status_code
                    if response.is_success:
                        progress.fields["response_format"] = "json" if is_json else "sse"
                    progress.emit("headers")
                if not response.is_success:
                    if response.status_code in (408, 429, 500, 502, 503, 504):
                        raise TransientModelError(f"评估模型服务返回 HTTP {response.status_code}")
                    raise ValueError(f"评估模型服务返回 HTTP {response.status_code}")
                if is_json:
                    body = json.loads(await response.aread())
                    if progress:
                        progress.observe(body, json_response=True)
                    return parse_response(body)
                async for line in response.aiter_lines():
                    if progress:
                        progress.sse_line(line)
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    event = json.loads(data)
                    if progress:
                        progress.observe(event)
                    if event.get("type") == "response.completed":
                        return parse_response(event.get("response"))
                    if event.get("type") == "response.incomplete":
                        raise IncompleteModelResponse("评估模型未能生成完整清单")
                    if event.get("type") in ("error", "response.failed"):
                        raise ValueError("评估模型未能生成完整清单")
    except httpx.TimeoutException:
        raise ModelRequestTimeout("评估模型请求超时") from None
    except (httpx.NetworkError, httpx.RemoteProtocolError):
        raise TransientModelError("无法连接评估模型服务") from None
    except httpx.HTTPError:
        raise ValueError("无法连接评估模型服务") from None
    except (json.JSONDecodeError, TypeError, AttributeError, KeyError):
        raise ValueError("评估模型服务返回的数据格式无效") from None
    raise TransientModelError("评估模型响应在完成前中断")


async def _run_cancellable(send, config, payload, timeout_s, cancelled):
    if cancelled and cancelled():
        raise InterruptedError("评估已取消")
    progress = _progress.get()
    if progress:
        progress.emit("sending")
    request = asyncio.create_task(send(config, payload, timeout_s))
    next_snapshot = time.monotonic() + _PROGRESS_INTERVAL_S
    try:
        while (cancelled or progress) and not request.done():
            if cancelled and cancelled():
                raise InterruptedError("评估已取消")
            poll_interval = .2 if cancelled else _PROGRESS_INTERVAL_S
            await asyncio.wait({request}, timeout=poll_interval)
            if progress and not request.done() and time.monotonic() >= next_snapshot:
                progress.emit("progress")
                next_snapshot = time.monotonic() + _PROGRESS_INTERVAL_S
        return await request
    finally:
        if not request.done():
            request.cancel()
        await asyncio.gather(request, return_exceptions=True)


def run_request(send, config, payload, timeout_s, cancelled, *, retry_transient=False,
                progress=None, request_context=None):
    """Emit optional per-attempt milestones to progress(dict), with no request or response content."""
    if not math.isfinite(timeout_s) or timeout_s <= 0:
        raise ValueError("等待时间须为正数")
    attempts = 2 if retry_transient else 1
    for attempt in range(1, attempts + 1):
        trace = _RequestProgress(progress, request_context, attempt, timeout_s)
        token = _progress.set(trace if progress is not None else None)
        try:
            result = asyncio.run(asyncio.wait_for(_run_cancellable(send, config, payload, timeout_s, cancelled), timeout_s))
        except (TimeoutError, TransientModelError) as exc:
            if cancelled and cancelled():
                trace.emit("cancelled")
                raise InterruptedError("评估已取消") from None
            if isinstance(exc, TimeoutError):
                trace.emit("timeout", reason="deadline")
            elif isinstance(exc, ModelRequestTimeout):
                trace.emit("timeout", reason="transport")
            else:
                trace.emit("failed", reason="transient")
            if attempt == attempts:
                if isinstance(exc, TimeoutError):
                    raise ModelRequestTimeout("模型请求超时") from None
                raise
        except InterruptedError:
            trace.emit("cancelled")
            raise
        except Exception:
            trace.emit("failed")
            raise
        else:
            trace.emit("completed")
            return result
        finally:
            _progress.reset(token)
