"""Run one real managed-solver turn against a fresh plate. Use --implementation for paired builds."""

import argparse
from collections import Counter
from datetime import datetime
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[3]
TASK = json.loads(Path(__file__).with_name("solver_spatial_smoke.json").read_text(encoding="utf-8"))["task"]
BRIEF = {
    "status": "ready", "brief_version": 1, "task_statement": TASK,
    "task_constraints": "仅观察给定部件，不改变模型。区间可合并相邻同状态的格，距离从给定起点沿程度量。",
    "brief": {"steps": ["确认资产与部件，在局部坐标按顺序读取给定线段的格材料，列出区间并解释两种首次命中。"]},
    "attachment_names": [], "model_sources": {},
}
EXPECTED = [["boundary", .5, .625], ["solid", .625, 1.375], ["boundary", 1.375, 1.5]]
MESSAGE = "执行题面并给出结论。"


def describe_calls(code):
    return [s for s in ("ALL_TOOLS", "search_tools", "describe_tool", "call_tool", "history_read", "state_read",
                        "geometry-query-spatial", "trace-segment", "project-save-finding")
            if s in code] or ["other"]


def find_trace(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return
    if isinstance(value, dict):
        if all(k in value for k in ("intervals", "first_possible", "first_solid")):
            yield value
        else:
            for child in value.values():
                yield from find_trace(child)
    if isinstance(value, list):
        for child in value:
            yield from find_trace(child)


def check_trace(value):
    merged = []
    for row in value["intervals"]:
        state = row["state"]
        start, end = [float(2 * Fraction(row[k])) for k in ("t_enter", "t_exit")]
        if merged and merged[-1][0] == state and merged[-1][2] == start:
            merged[-1][2] = end
        else:
            merged.append([state, start, end])
    first = [float(2 * Fraction(value[k]["t_enter"])) for k in ("first_possible", "first_solid")]
    return {"intervals_m": merged, "first_distances_m": first, "matches_plate": merged == EXPECTED and first == [.5, .625]}


def parse_rollout(path):
    turns = []
    ids = set()
    usage = Counter()
    actions = []
    answer = None
    trace = None
    started = None
    first_available = None
    errors = []
    pending = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        row = json.loads(raw)
        p = row["payload"]
        timestamp = datetime.fromisoformat(row["timestamp"])
        if started is None:
            started = timestamp
        if row["type"] == "response_item":
            if p.get("type") in ("custom_tool_call", "function_call"):
                code = p.get("input", p.get("arguments", "")) + " " + str(p.get("name", ""))
                pending[p.get("call_id")] = code
                actions.append(describe_calls(code))
            if p.get("type") in ("custom_tool_call_output", "function_call_output"):
                since_start = round((timestamp - started).total_seconds(), 3)
                code = pending.pop(p.get("call_id"), "")
                response = str(p.get("output"))
                if turns and "is not a function" in str(p.get("output")) and "mcp__angrid__" in str(p.get("output")):
                    turns[-1]["bridge_error"] = "AnGrid MCP function unavailable at first call"
                    errors.append(since_start)
                elif first_available is None and ("mcp__angrid__" in response or (
                        "mcp__angrid__" in code and "Script completed" in response and "Output:" in response)):
                    first_available = since_start
                for value in find_trace(p.get("output")):
                    trace = check_trace(value)
            if p.get("phase") == "final_answer":
                answer = "".join(c.get("text", "") for c in p.get("content", []))
        elif row["type"] == "token_usage_record" and p["response_id"] not in ids:
            ids.add(p["response_id"])
            sample = p["usage"]
            usage.update(sample)
            turns.append({"actions": actions or [["message"]], "usage": sample})
            actions = []
            if p.get("turn_token_usage"):
                assert p["turn_token_usage"]["total_tokens"] == usage["total_tokens"]
    assert turns
    return {"requests": turns, "request_count": len(turns), "usage": dict(usage), "answer": answer,
            "trace_in_rollout": trace, "mcp_unavailable_seconds_from_rollout_start": errors,
            "first_observed_mcp_available_seconds_from_rollout_start": first_available}


def plan_fixture(server, doc, profile):
    """Exercise the workbench's persisted planner and record the provider's usage at response completion."""
    from angrid.agent.planner import planned_read_templates
    from angrid.agent.structured_response import _RequestProgress

    usage_by_attempt = {}
    observe = _RequestProgress.observe

    def count(progress, event, *, json_response=False):
        observe(progress, event, json_response=json_response)
        if not json_response and event.get("type") != "response.completed":
            return
        response = event if json_response else event["response"]
        usage = response.get("usage", {})
        counters = {k: usage[k] for k in ("input_tokens", "output_tokens", "total_tokens") if k in usage}
        counters["cached_input_tokens"] = usage.get("input_tokens_details", {}).get("cached_tokens", 0)
        usage_by_attempt[progress.fields["started_at"]] = counters

    server.briefs.create(doc, TASK, BRIEF["task_constraints"], [])
    started = monotonic()
    with patch.object(_RequestProgress, "observe", count):
        server.briefs.start(doc)
        while True:
            report = server.briefs.get(doc)
            if report["status"] not in ("running", "pending"):
                break
            if monotonic() - started > 650:
                raise TimeoutError("planner exceeded the wall budget")
            sleep(.15)
    assert report["status"] == "ready", report.get("error")
    brief = server.briefs.get(doc, for_solver=True)
    requests = []
    usage = Counter()
    for req in report["planning_progress"]["requests"]:
        sample = usage_by_attempt.get(req["started_at"], {})
        if req["event"] == "completed":
            assert "total_tokens" in sample
        requests.append({"segment": req["context"]["segment"], "attempt": req["attempt"], "event": req["event"],
                         "elapsed_ms": req["elapsed_ms"], "usage": sample})
        usage.update(sample)
    return brief, {"wall_seconds": round(monotonic() - started, 3), "requests": requests, "request_count": len(requests),
                   "usage": dict(usage), "brief": brief["brief"], "scene": brief["planning_scene"],
                   "templates": planned_read_templates(brief["brief"]["steps"], profile)}


def run(implementation, config_path, scratch, planned_step=None, real_plan=False):
    sys.path.insert(0, str(implementation))
    from angrid.agent import config, runtime
    from angrid.transport.server import create_server

    identities = {str(f.relative_to(implementation)): sha256(f.read_bytes()).hexdigest()
                  for f in [implementation / "angrid" / name for name in (
                      "agent/config.py", "agent/runtime.py", "agent/planner.py", "transport/mcp.py",
                      "protocol/tool_discovery.py", "protocol/tool_profiles.py")] if f.exists()}
    def home(doc_id):
        return scratch / "codex" / doc_id

    with patch.object(config, "project_codex_home", home), patch.object(runtime, "project_codex_home", home), \
            create_server(db_path=scratch / "workbench.db") as server:
        server.agent.config_path = config_path
        server.briefs.config_path = config_path
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .05})
        thread.start()
        try:
            doc = server.documents.create("材料测量")["id"]
            with server.documents.use(doc) as session:
                plate = session.invoke("geometry-create-plate", {
                    "width_m": 1., "depth_m": 1., "thickness_m": 1., "voxel_size_m": .125},
                    expected_revision=session.revision)
                assert plate["status"] == "ok", plate.get("error")
                ref = plate["result"]["asset_ref"]
                entity = session.invoke("instantiate_geometry_asset", {
                    "base_version": 0, "asset_ref": ref, "entity_id": "specimen", "translation_m": [0, 0, 0]},
                    expected_revision=session.revision)
                assert entity["status"] == "ok", entity.get("error")
            plan = None
            both_start = monotonic()
            if real_plan:
                brief, plan = plan_fixture(server, doc, config.load_config(config_path).tool_profile)
            else:
                brief = {**BRIEF, "brief": {"steps": [planned_step]}} if planned_step is not None else BRIEF
            start = monotonic()
            state = server.agent.send(doc, MESSAGE, task_brief=brief, skip_review=True)
            while (state["status"] == "running" or (state["status"] != "failed" and
                   (not state["turns"] or state["turns"][-1]["status"] == "running"))):
                if monotonic() - start > 450:
                    server.agent.cancel(doc)
                    raise TimeoutError("solver exceeded the 450-second wall budget")
                sleep(.35)
                state = server.agent.get_state(doc)
            elapsed = monotonic() - start
            turn, = state["turns"]
            assert turn["status"] == "completed", (turn["status"], turn["error"], state["error"],
                                                   state["verification"].get("error"))
            journal = server.calls.page(doc, limit=100, order="asc")["calls"]
            records = [r for r in journal if r.get("trace_id") == turn["trace_id"]]
            paths = list(home(doc).rglob("rollout-*.jsonl"))
            assert len(paths) == 1
            result = parse_rollout(paths[0])
            result.update(wall_seconds=round(elapsed, 3), turn_ms=turn["duration_ms"], asset_ref=ref,
                          thread_id=turn["codex_thread_id"], model=turn["model"], effort=turn["reasoning_effort"],
                          calls=[{"tool": r["tool"], "status": r["status"], "id": r["id"]} for r in records],
                          workbench_token_usage=turn["token_usage"], workbench_usage_samples=len(turn["usage_samples"]),
                          implementation_sha256=identities)
            if real_plan:
                result["planner"] = plan
                combined = Counter(plan["usage"])
                combined.update(result["usage"])
                combined["uncached_input_tokens"] = combined["input_tokens"] - combined["cached_input_tokens"]
                result["end_to_end"] = {"wall_seconds": round(start + elapsed - both_start, 3),
                                        "request_count": result["request_count"] + plan["request_count"],
                                        "usage": dict(combined)}
            return result
        finally:
            server.shutdown()
            thread.join()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--implementation", type=Path, default=ROOT)
    ap.add_argument("--config", type=Path, default=ROOT / ".angrid" / "agent.json")
    ap.add_argument("--output", type=Path, required=True)
    plans = ap.add_mutually_exclusive_group()
    plans.add_argument("--planned-step", help="Replace the fixture's single plan step for an explicit handoff trial")
    plans.add_argument("--real-plan", action="store_true", help="Generate a full brief in this project via TaskBriefs")
    ap.add_argument("--scratch", type=Path, help="Retain the raw trial inputs and logs in this new directory")
    ap.add_argument("--rollout", type=Path, help="Read existing provider records without a new solver turn")
    args = ap.parse_args()
    if args.rollout:
        result = parse_rollout(args.rollout)
    elif args.scratch:
        args.scratch.mkdir(exist_ok=False)
        result = run(args.implementation.resolve(), args.config.resolve(), args.scratch.resolve(), args.planned_step,
                     args.real_plan)
    else:
        with TemporaryDirectory(prefix="angrid-budget-trial-") as scratch:
            result = run(args.implementation.resolve(), args.config.resolve(), Path(scratch), args.planned_step,
                         args.real_plan)
    if args.planned_step is not None and not args.rollout:
        result["planned_step"] = args.planned_step
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: result[k] for k in ("request_count", "usage", "trace_in_rollout")}))


if __name__ == "__main__":
    main()
