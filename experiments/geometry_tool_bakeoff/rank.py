"""Read-only candidate ranking, using the same Jev primitives for objects and regions."""

from hashlib import sha256
import json
import math
from pathlib import Path

from experiments.jev_gateway import gateway
from experiments.jev_gateway.run import save
from experiments.jev_voxel_noul import provider


class Recording:
    def __init__(self, path: Path, mode: str):
        self.path = path
        self.mode = mode
        self.records = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def ask(self, key, kind, state, questions):
        payload = json.dumps([gateway.MODEL, state, questions], ensure_ascii=True,
                             separators=(",", ":"), allow_nan=False).encode()
        digest = sha256(payload).hexdigest()
        if key not in self.records:
            if self.mode != "record":
                raise ValueError(f"Missing recorded request {key}")
            ask = provider.query if kind == "noul" else gateway.decide
            answers, receipt = ask(state, questions)
            self.records[key] = dict(input_sha256=digest, answers=answers, receipt=receipt)
            save(self.path, self.records)
        row = self.records[key]
        if (row["input_sha256"] != digest or row["receipt"]["returned_model"] != gateway.MODEL
                or row["receipt"]["http"] != 200):
            raise ValueError(f"Request does not match recording {key}")
        return row["answers"]


def select(recording, case, kind, state, predicates, *, limit, allow_absent):
    """Return up to limit IDs per predicate. State exposes only anonymous geometry evidence."""
    ids = list(state["candidates"])
    if (limit < 1 or not ids or not predicates or "unknown" in ids
            or kind not in {"choice", "noul"} or (allow_absent and limit != 1)):
        raise ValueError("Invalid candidate ranking request")
    questions = {}
    for role, predicate in predicates.items():
        if kind == "choice":
            options = {rid: f"Candidate {rid} in candidates." for rid in ids}
            if allow_absent:
                options["unknown"] = "No candidate fits the description."
            questions[role] = {"type": kind, "criteria": options, "instructions": predicate +
                               " Rank candidates by the geometric evidence for this description, best first."}
        else:
            for rid in ids:
                questions[f"{role}_{rid}"] = {
                    "type": kind, "instructions": f"Evaluate only candidates.{rid}. {predicate} "
                    "Does this candidate satisfy the description, given its own geometric evidence?"}
    answers = recording.ask(f"{case}/{kind}", kind, state, questions)
    if set(answers) != set(questions):
        raise ValueError(f"Unexpected decision IDs for {case}")
    if kind == "noul":
        provider.validate_answers(questions, answers)
    selected = {}
    for role in predicates:
        if kind == "choice":
            answer = answers[role]
            scores = answer["probabilities"]
            first = answer["choice"]
            if (answer["type"] != "choice" or set(scores) != set(questions[role]["criteria"])
                    or first not in scores or any(type(p) not in (int, float) or not math.isfinite(p)
                                                  or not 0 <= p <= 1 for p in scores.values())):
                raise ValueError(f"Invalid Choice record for {role}")
            ranked = [first, *sorted((rid for rid in ids if rid != first), key=lambda rid: (-scores[rid], rid))]
            selected[role] = [] if first == "unknown" else ranked[:limit]
        else:
            scores = {rid: answers[f"{role}_{rid}"]["noul"] for rid in ids}
            ranked = sorted(ids, key=lambda rid: (-scores[rid], rid))
            selected[role] = [rid for rid in ranked[:limit] if not allow_absent or scores[rid] >= .7]
    return selected
