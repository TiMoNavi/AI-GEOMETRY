"""Summarize completed planner, solver and verifier responses without double-counting cached prefixes."""
import json
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def usage(rows):
    return {key: sum(r[key] for r in rows if r.get(key) is not None) for key in (
        "input_tokens", "cached_input_tokens", "output_tokens", "total_tokens")}


def solver_requests(home):
    rows = []
    observed = set()
    for log in sorted((home / "sessions").rglob("rollout-*.jsonl")):
        actions = []
        for line in log.open(encoding="utf-8"):
            row = json.loads(line)
            data = row["payload"]
            if row["type"] == "response_item":
                if data.get("type") in {"function_call", "custom_tool_call"}:
                    code = data.get("input") or data.get("arguments") or ""
                    actions.append(code.strip()[:350])
                elif data.get("phase") == "final_answer":
                    actions.append("final_answer")
            if row["type"] == "token_usage_record" and data["response_id"] not in observed:
                observed.add(data["response_id"])
                rows.append({"response_id": data["response_id"], "turn_id": data["turn_id"],
                             "timestamp": row["timestamp"], "action_prefixes": actions, **data["usage"]})
                actions = []
    return rows


def summarize(number):
    folder = HERE / f"task{number:02}"
    status = read(folder / "status.json")
    agent = read(folder / "agent.json")
    progress = read(folder / "brief.json")["planning_progress"]
    verification = agent.get("verification") or {}
    structured = [json.loads(s) for s in (folder / "structured_usage.jsonl").read_text(encoding="utf-8").splitlines()]
    structured = list({r["response_id"]: r for r in structured}.values())
    solver = solver_requests(ROOT / ".angrid/agent-workspaces" / status["document_id"])
    turns = agent["turns"]
    workbench_sum = sum(t["token_usage"]["total_tokens"] for t in turns if t.get("token_usage"))
    by_stage = {}
    for name, attempts in [("planning", progress["requests"]), ("verification", verification.get("requests", []))]:
        rows = [r for r in structured if (r["stage"] == "planning") == (name == "planning")]
        by_stage[name] = {"logged_attempts": len(attempts), "attempt_statuses": dict(Counter(a["event"] for a in attempts)),
                          "usage_count": len(rows), "usage": usage(rows),
                          "sum_attempt_seconds": round(sum(a["elapsed_ms"] for a in attempts)/1000, 3)}
    by_stage["solver"] = {"usage_count": len(solver), "usage": usage(solver),
                          "turn_seconds": [round(t["duration_ms"]/1000, 3) for t in turns if t.get("duration_ms") is not None],
                          "workbench_samples": sum(len(t["usage_samples"]) for t in turns),
                          "workbench_tokens": workbench_sum, "matches_workbench": workbench_sum == usage(solver)["total_tokens"]}
    complete = [*structured, *solver]
    totals = usage(complete)
    report = {"document_id": status["document_id"], "status": status["status"],
              "planning_wall_seconds": status.get("planning_wall_seconds"), "end_to_end_wall_seconds": status.get("end_to_end_wall_seconds"),
              "stages": by_stage, "provider_usage_responses": len(complete), "usage": totals,
              "uncached_input_tokens": totals["input_tokens"] - totals["cached_input_tokens"],
              "solver_responses": solver,
              "note": "A failed request without a provider usage record has unknown usage. Durations summed across concurrent review requests can exceed review wall time."}
    (folder / "metrics.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print({k:v for k,v in report.items() if k not in ("solver_responses", "note")})


if __name__ == "__main__":
    summarize(int(sys.argv[1]))
