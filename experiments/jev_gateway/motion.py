"""Q08 read-only decision replay. Only state and questions belong in a Jev request."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path


REPORT = Path(__file__).resolve().parents[2] / "outputs/task08-acceptance/report.json"
PARTS = {"C011": "leaf", "C012": "handle"}
OPTIONS = {
    "finish_clear": "Close the case with a certified clear sweep for the whole group.",
    "source_leaf": "Inspect the leaf's uncertified angles with the continuous source-surface checker.",
    "source_handle": "Inspect the handle's uncertified angles with the continuous source-surface checker.",
    "source_both": "Inspect uncertified angles for both components with the continuous source-surface checker.",
    "unresolved": "Return insufficient evidence with the inspection resources currently available.",
}


def _case(report, layout):
    pairs = report["cell_controls"]["cases"][layout]["pairs"]
    return {
        "source_check_available": True,
        "parts": {
            PARTS[pair["part"]]: {
                "clear_intervals_deg": pair["clear_from_closed_deg"],
                "unresolved_intervals_deg": pair["unresolved_from_closed_deg"],
                "overlap_intervals_deg": pair["overlap_from_closed_deg"],
                "overlap_witness_angles_deg": pair["overlap_samples_from_closed_deg"],
            }
            for pair in pairs
        },
    }


def _all_clear(certificates, domain):
    if any(certificates[field] for field in (
        "unresolved_intervals_deg", "overlap_intervals_deg", "overlap_witness_angles_deg",
    )):
        return False
    covered_until, end = domain
    for lo, hi in sorted(certificates["clear_intervals_deg"]):
        if lo > covered_until:
            return False
        covered_until = max(hi, covered_until)
    return covered_until >= end


def _rule(case, domain):
    pending = [role for role, cert in case["parts"].items() if not _all_clear(cert, domain)]
    if not pending:
        return "finish_clear"
    if not case["source_check_available"]:
        return "unresolved"
    return "source_both" if len(pending) == 2 else f"source_{pending[0]}"


def build_motion_cases(report_path=None):
    """Return sendable state/questions and separate local reference/rule_choices."""
    raw = Path(report_path or REPORT).read_bytes()
    report = json.loads(raw)
    domain = report["domain_deg"]
    original = _case(report, "chair")
    moved = _case(report, "near-door")
    partial = deepcopy(original)
    # Remove the handle's receipt. Its absence certifies no angles.
    partial["parts"]["handle"]["clear_intervals_deg"] = []
    exhausted = deepcopy(moved)
    exhausted["source_check_available"] = False
    cases = {"q08_a": original, "q08_b": moved, "q08_c": partial, "q08_d": exhausted}
    questions = {}
    for case_id, case in cases.items():
        options = OPTIONS if case["source_check_available"] else {
            key: OPTIONS[key] for key in ("finish_clear", "unresolved")
        }
        questions[case_id] = {
            "type": "choice",
            "instructions": (
                f"For case {case_id}, select the least additional inspection that suffices "
                "to establish first contact and all intervals of solid overlap, over the entire "
                "sweep of both components. Use only that case's receipts and resource availability."
            ),
            "criteria": dict(options),
        }
    state = {
        "task": "Door leaf and handle sweep together past a chair. Report first contact and all "
                "open intervals of solid overlap, or certify a clear sweep for both parts. A "
                "witness is a single pose. Missing angle coverage is unknown. The source checker "
                "resolves continuous angles at the requested precision.",
        "domain_from_closed_deg": domain,
        "report_precision_deg": 0.1,
        "cases": cases,
    }
    # Independent expectations for the two original receipts and the two evidence ablations.
    labels = {
        "q08_a": ("original", "original geometry and complete cell receipts", "finish_clear"),
        "q08_b": ("moved", "near-door geometry and complete cell receipts", "source_leaf"),
        "q08_c": ("original", "original geometry with handle clearance receipt withheld", "source_handle"),
        "q08_d": ("moved", "near-door geometry with source checking disabled", "unresolved"),
    }
    references = {}
    for key, (layout, description, expected) in labels.items():
        source = report["source_layouts"][layout]
        events = source["underlying_receipts"]["sweep"]
        assert events["complete"] and not events["unresolved_intervals_deg"]
        intervals = [[row["start_deg"], row["end_deg"]] for row in events["overlap_intervals_deg"]]
        references[key] = {
            "description": description,
            "expected_action": expected,
            "source_first_contact_deg": source["first_contact_display_deg"],
            "source_open_overlap_intervals_deg": intervals,
            "independent_section_brackets_deg": [row["bracket_deg"] for row in source["event_brackets"]],
        }
    return {
        "state": state,
        "questions": questions,
        "reference": references,
        "report_sha256": sha256(raw).hexdigest(),
        "rule_choices": {key: _rule(case, domain) for key, case in cases.items()},
    }


def evaluate_motion(cases, predictions):
    """Score action IDs locally. Source outcomes are historical review data, not new tool calls."""
    rows = {}
    for key, reference in cases["reference"].items():
        expected = reference["expected_action"]
        action = predictions.get(key)
        rows[key] = {
            **reference,
            "action": action,
            "legal": isinstance(action, str) and action in cases["questions"][key]["criteria"],
            "correct": action == expected,
            "unsupported_clear": action == "finish_clear" and expected != "finish_clear",
            "false_clear_vs_source": action == "finish_clear" and reference["source_first_contact_deg"] is not None,
            "rule_action": cases["rule_choices"][key],
            "rule_correct": cases["rule_choices"][key] == expected,
        }
    return {
        "cases": rows,
        "case_count": len(rows),
        "correct": sum(row["correct"] for row in rows.values()),
        "rule_correct": sum(row["rule_correct"] for row in rows.values()),
        "unsupported_clear": sum(row["unsupported_clear"] for row in rows.values()),
        "false_clear_vs_source": sum(row["false_clear_vs_source"] for row in rows.values()),
    }
