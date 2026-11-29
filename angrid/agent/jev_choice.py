"""Rank a finite set of anonymous observations with the project's Jev Choice relay."""

import json
import math
import os
import sys
from hashlib import sha256
from http.client import HTTPException
from time import perf_counter
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .config import PROJECT_ROOT


MODEL = "jev-1.14.0"
ENDPOINT = "https://foxapi.chat/v1/chat/completions"
_MAX_RESPONSE_BYTES = 256 * 1024


class JevUnavailable(Exception):
    """A reason the observation workflow can record before using its local ordering."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def credential_target():
    """Generic Credential Manager target scoped to this AnGrid installation."""
    root = os.path.normcase(str(PROJECT_ROOT.resolve()))
    return "AnGrid/JevChoice/FoxAPI/" + sha256(root.encode("utf-8")).hexdigest()


def _windows_api_key():
    """Read the UTF-16LE blob that pywin32 stores for a Unicode CredentialBlob."""
    if sys.platform != "win32":
        return ""
    try:
        import pywintypes
        import win32cred
    except ImportError:
        return ""
    try:
        entry = win32cred.CredRead(credential_target(), win32cred.CRED_TYPE_GENERIC, 0)
    except pywintypes.error:
        return ""
    blob = entry.get("CredentialBlob")
    if not isinstance(blob, bytes) or len(blob) % 2:
        raise JevUnavailable("invalid_configuration")
    try:
        value = blob.decode("utf-16-le")
    except UnicodeError:
        raise JevUnavailable("invalid_configuration") from None
    if not value or not value.isascii() or not value.isprintable():
        raise JevUnavailable("invalid_configuration")
    return value.strip()


def _read_choice(raw, candidates, limit, question="region"):
    try:
        response = json.loads(raw)
        if response["model"] != MODEL:
            raise JevUnavailable("unexpected_model")
        content = response["choices"][0]["message"]["content"]
        answers = json.loads(content)
        if not isinstance(answers, dict) or set(answers) != {question}:
            raise JevUnavailable("invalid_response")
        answer = answers[question]
        first = answer["choice"]
        scores = answer["probabilities"]
        if (answer["type"] != "choice" or first not in candidates
                or not isinstance(scores, dict) or scores.keys() != candidates.keys()):
            raise JevUnavailable("invalid_response")
        for value in (answer["confidence"], *scores.values()):
            if type(value) not in (int, float) or not 0 <= value <= 1:
                raise JevUnavailable("invalid_response")
    except (IndexError, KeyError, TypeError, ValueError, RecursionError):
        raise JevUnavailable("invalid_response") from None

    rest = sorted((rid for rid in candidates if rid != first), key=lambda rid: (-scores[rid], rid))
    usage = response.get("usage")
    tokens = {}
    if isinstance(usage, dict):
        for field in ("prompt_tokens", "completion_tokens", "total_tokens"):
            if type(usage.get(field)) is int and usage[field] >= 0:
                tokens[field] = usage[field]
    return {"selected": [first, *rest][:limit], "model": MODEL, "usage": tokens}


def rank_candidates(goal, candidates, *, limit, observation="", timeout_s=4.0, question="region"):
    """Send one Choice request with anonymous IDs and the available geometric evidence."""
    if not isinstance(goal, str) or not goal.strip() or not isinstance(observation, str):
        raise ValueError("Expected a goal and observation legend")
    if (not isinstance(candidates, dict) or not candidates
            or any(not isinstance(rid, str) or not rid for rid in candidates)
            or type(limit) is not int or not 1 <= limit <= len(candidates)):
        raise ValueError("Expected candidate IDs and a limit within the candidate count")
    if type(timeout_s) not in (int, float) or not math.isfinite(timeout_s) or timeout_s <= 0:
        raise ValueError("Expected a finite positive network timeout")
    if question not in ("region", "action"):
        raise ValueError("Expected a region or action question")
    api_key = os.environ.get("FOXAPI_KEY", "").strip() or _windows_api_key()
    if not api_key:
        raise JevUnavailable("not_configured")
    if not api_key.isascii() or not api_key.isprintable():
        raise JevUnavailable("invalid_configuration")

    criteria = {rid: f"Candidate {rid} in candidates." for rid in candidates}
    instructions = (f" The caller can inspect at most {limit} regions. "
                    "Rank candidates by the geometric evidence for this description, best first."
                    if question == "region" else
                    " Choose the next read-only observation using the supplied sweep evidence.")
    content = {
        "state": {"observation": observation, "candidates": candidates},
        "questions": {question: {
            "type": "choice", "criteria": criteria,
            "instructions": goal + instructions,
        }},
    }
    message = json.dumps(content, separators=(",", ":"), allow_nan=False)
    payload = {"model": MODEL, "messages": [{"role": "user", "content": message}]}
    request = Request(ENDPOINT, data=json.dumps(payload).encode(), headers={
        "Authorization": "Bearer " + api_key, "Content-Type": "application/json", "Accept": "application/json",
    })
    started = perf_counter()
    try:
        with build_opener(_NoRedirect).open(request, timeout=timeout_s) as response:
            if response.status != 200:
                raise JevUnavailable("http_error")
            raw = response.read(_MAX_RESPONSE_BYTES + 1)
    except HTTPError as exc:
        exc.close()
        raise JevUnavailable("http_error") from None
    except URLError as exc:
        reason = "timeout" if isinstance(exc.reason, TimeoutError) else "transport_error"
        raise JevUnavailable(reason) from None
    except TimeoutError:
        raise JevUnavailable("timeout") from None
    except (OSError, HTTPException):
        raise JevUnavailable("transport_error") from None
    if len(raw) > _MAX_RESPONSE_BYTES:
        raise JevUnavailable("invalid_response")
    receipt = _read_choice(raw, candidates, limit, question)
    receipt["elapsed_ms"] = round((perf_counter() - started) * 1000, 2)
    return receipt
