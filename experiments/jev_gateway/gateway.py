"""Probe the supplied relay and send Jev's typed decision requests."""

import argparse
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
from time import perf_counter
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener


FOX = "https://foxapi.chat"
MODEL = "jev-1.14.0"
CHAT_PATH = "/v1/chat/completions"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def call(provider, path, payload=None):
    if provider != "fox":
        raise ValueError("This experiment uses the FoxAPI relay")
    origin, key_name = FOX, "FOXAPI_KEY"
    key = os.environ.get(key_name)
    if not key:
        raise SystemExit(f"Set {key_name} for {origin}")
    body = None if payload is None else json.dumps(payload).encode()
    request = Request(origin + path, data=body, headers={
        "Authorization": f"Bearer {key}", "Content-Type": "application/json",
        "Accept": "application/json",
    })
    started = perf_counter()
    receipt = {"endpoint": origin + path}
    if payload:
        receipt["requested_model"] = payload["model"]
        receipt["request_sha256"] = sha256(body).hexdigest()
    try:
        try:
            response = build_opener(NoRedirect).open(request, timeout=45)
        except HTTPError as exc:
            response = exc
        with response:
            receipt["http"] = response.status
            receipt["media_type"] = response.headers.get_content_type()
            raw = response.read()
        try:
            data = json.loads(raw)
        except (UnicodeError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        error = data.get("error")
        if isinstance(error, dict):
            for field in ("code", "message"):
                value = str(error.get(field) or "").replace(key, "[redacted]")
                value = re.sub(r"sk-[a-zA-Z0-9_-]+", "[redacted]", value)
                if value:
                    receipt["error_" + field] = value[:320]
    except (URLError, TimeoutError, OSError) as exc:
        receipt["transport_error"] = type(exc).__name__
        data = {}
    receipt["seconds"] = round(perf_counter() - started, 3)
    return data, receipt


def decide(state, questions):
    content = json.dumps({"state": state, "questions": questions}, separators=(",", ":"))
    data, receipt = call("fox", CHAT_PATH, {
        "model": MODEL, "messages": [{"role": "user", "content": content}],
    })
    receipt.update(returned_model=data.get("model"), usage=data.get("usage"))
    if receipt.get("http") != 200 or data.get("model") != MODEL:
        raise ValueError(f"Jev request failed: {receipt}")
    message = data["choices"][0]["message"]
    answers = json.loads(message["content"])
    if not isinstance(answers, dict) or set(answers) != set(questions):
        raise ValueError("Answer keys differ from the submitted question IDs")
    for key, answer in answers.items():
        options = questions[key]["criteria"]
        probabilities = answer["probabilities"]
        if (answer.get("type") != "choice" or answer.get("choice") not in options
                or set(probabilities) != set(options)):
            raise ValueError(f"Invalid Choice or unexpected candidate ID for {key}")
        for value in [answer.get("confidence"), *probabilities.values()]:
            if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 1:
                raise ValueError(f"Invalid probability or confidence for {key}")
    return answers, receipt


def smoke():
    data, listing = call("fox", "/v1/models")
    ids = [item["id"] for item in data.get("data", [])
           if isinstance(item, dict) and isinstance(item.get("id"), str)]
    listed = [name for name in ids if re.search("jev|typesafe", name, re.I)]
    listing.update(model_count=len(ids), jev_related_ids=listed)
    probes = [listing]
    state = {"interval_deg": [64.97, 65.03], "maximum_width_deg": 0.1}
    questions = {"route": {"type": "choice",
                           "instructions": "Is the interval within the requested width?",
                           "criteria": {"ready": "Within tolerance", "refine": "Too wide"}}}
    _, native = call("fox", "/v1/systemone", {
        "model": MODEL, "state": state, "questions": questions})
    probes.append(native)
    answers, chat = decide(state, questions)
    probes.append({**chat, "answers": answers})
    return probes


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    result = json.dumps(smoke(), indent=2, ensure_ascii=False)
    if args.out:
        args.out.write_text(result + "\n", encoding="utf-8")
    print(result)
