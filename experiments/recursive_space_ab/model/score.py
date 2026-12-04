"""Score answer and observed evidence separately. This evaluator never calls the model."""

import argparse
import json
from pathlib import Path
from run import CANDIDATES, CONSTRAINTS, HERE, packets

# Archived Q05 reference values, also checked in the placement experiment.
# Splitting the same physical mesh into separate glTF nodes preserves these values.
REFERENCE_DISTANCES = {"P1": .4700, "P2": 1.3700, "P3": 1.1962}


def grade(trace, evidence):
    records = packets(evidence[trace["scene"]])
    response = trace.get("final") or {}
    rows = response.get("rows", [])
    by_candidate = {r.get("candidate"): r for r in rows if isinstance(r, dict)}
    seen = set(trace["received_ids"])
    missing, wrong = [], []
    if len(rows) != len(CANDIDATES) or set(by_candidate) != set(CANDIDATES):
        wrong.append("row count or candidate labels")
    for candidate in CANDIDATES:
        row = by_candidate.get(candidate, {})
        if row.get("valid") is not (candidate != "P1"):
            wrong.append(f"{candidate}/valid")
        doors = row.get("door_m", [])
        if len(doors) != 1 or not isinstance(doors[0], (float, int)) or abs(doors[0] - REFERENCE_DISTANCES[candidate]) > .001:
            wrong.append(f"{candidate}/door_distance")
        for key in CONSTRAINTS:
            check = row.get("checks", {}).get(key, {})
            receipt = check.get("id")
            if receipt != records[candidate, key]["id"] or receipt not in seen:
                missing.append(f"{candidate}/{key}")
            if check.get("ok") is not (candidate != "P1" or key != "doors"):
                wrong.append(f"{candidate}/{key}/decision")
    if response.get("winner") != "P2":
        wrong.append("winner")
    reports = [r["usage"] for r in trace["responses"]]
    cached = [r.get("input_tokens_details", {}).get("cached_tokens") for r in reports]
    input_tokens = sum(r["input_tokens"] for r in reports)
    cached_input = sum(cached) if all(isinstance(n, int) for n in cached) else None
    return {"scene": trace["scene"], "arm": trace["arm"], "model": trace["model"], "effort": trace["effort"],
            "responses": len(reports), "calls": trace["tool_calls"], "invalid": trace["invalid_calls"],
            "receipt_rows_returned": len(trace["received_ids"]), "missing_evidence": missing, "wrong": wrong,
            "winner": response.get("winner"), "first_evidence_s": trace["first_evidence_s"], "elapsed_s": trace["elapsed_s"],
            "input_tokens": input_tokens, "cached_input_tokens": cached_input,
            "uncached_input_tokens": input_tokens-cached_input if cached_input is not None else None,
            "output_tokens": sum(r["output_tokens"] for r in reports), "total_tokens": sum(r["total_tokens"] for r in reports)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--traces", type=Path, default=HERE / "traces")
    parser.add_argument("--out", type=Path, default=HERE / "metrics.json")
    args = parser.parse_args()
    evidence = json.loads((HERE.parent / "placement/evidence.json").read_bytes())
    paths = sorted(args.traces.glob("*.json"))
    if len(paths) != 4:
        parser.error("expected four trial traces")
    metrics = [grade(json.loads(p.read_bytes()), evidence) for p in paths]
    args.out.write_text(json.dumps(metrics, indent=2, ensure_ascii=False), encoding="utf8")
    print(args.out)
