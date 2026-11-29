"""Review the unchanged first answer and evidence from the archived task 08 run."""

from collections import Counter
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
from argparse import ArgumentParser

from angrid.agent.config import load_config
from angrid.agent.verifier import run_task_verifier


def main(output, aggregate_only):
    folder = Path(__file__).parent / "task08" / "fresh-run"
    names = ("brief.json", "first-answer.md", "first-trace.json", "checklist.json", "agent.json")
    sources = {name: (folder / name).read_bytes() for name in names}
    agent = json.loads(sources["agent.json"])
    request = next(event["content"] for event in agent["events"] if event.get("role") == "user")
    config = replace(load_config(), model=agent["model"], reasoning_effort=agent["reasoning_effort"])
    evidence = json.loads(sources["first-trace.json"])
    checklist = json.loads(sources["checklist.json"])
    if aggregate_only:
        checklist = [item for item in checklist if item["requirement_id"] in {"R8", "R13"}]
        retained = {"call:35", "call:41", "call:42", "call:52", "call:53", "call:67", "call:68"}
        evidence["records"] = {key: record for key, record in evidence["records"].items()
                               if not key.startswith("call:") or key in retained}
    verdict = run_task_verifier(
        json.loads(sources["brief.json"]), sources["first-answer.md"].decode("utf-8"), evidence, config,
        user_request=request, requirements=checklist, allow_exports=True,
    )
    verdict["replay"] = {
        "sha256": {name: sha256(content).hexdigest() for name, content in sources.items()},
        "model": config.model,
        "reasoning_effort": config.reasoning_effort,
        "evidence_counts": dict(Counter(record["kind"] for record in evidence["records"].values())),
        "aggregate_only": aggregate_only,
        "evaluated_requirements": [item["requirement_id"] for item in checklist],
    }
    destination = output or folder / ("aggregate-only-review.json" if aggregate_only else "frozen-first-review.json")
    destination.write_text(json.dumps(verdict, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    counts = Counter(check["status"] for check in verdict["checks"])
    print(destination, verdict["status"], dict(counts), flush=True)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Destination for a separate replay result")
    parser.add_argument("--aggregate-only", action="store_true", help="Review just the two foot-contact items without per-foot measurements")
    options = parser.parse_args()
    main(options.output, options.aggregate_only)
