"""Q01 read-only comparison of a routing decision with a local interval-width test."""

from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from hashlib import sha256
import json
from math import isclose
from pathlib import Path


REPORT = Path(__file__).resolve().parents[2] / "outputs/task01-acceptance/report.json"
TOLERANCE_DEG = 0.1
OPTIONS = {
    "report_angle": "Report the current interval for the unsigned door-to-wall plane angle.",
    "read_source": "Request the full-precision source-patch angle for this snapshot.",
}


def _case(receipt, increment_deg):
    # The source tool returns a scalar. Enclose it when limiting the precision sent to Jev.
    angle = Decimal(str(receipt["angle_deg"]))
    increment = Decimal(increment_deg)
    if not angle.is_finite() or not 0 <= angle <= 90:
        raise ValueError("expected an unsigned source-plane angle in degrees")
    quotient = angle / increment
    interval = [float(quotient.to_integral_value(rounding=mode) * increment)
                for mode in (ROUND_FLOOR, ROUND_CEILING)]
    patch_refs = {}
    for role, key, expected_part in (("door_leaf", "surface_a", "C011"), ("host_wall", "surface_b", "C002")):
        patch = receipt[key]
        if (patch["part_id"] != expected_part or patch["patch_dimension"] != 2 or
                patch["patch_coverage"] != "complete_for_source_mesh"):
            raise ValueError(f"missing area witness for {role}")
        patch_refs[role] = {field: patch[field] for field in ("part_id", "depth", "morton", "face_id")}
    return {
        "snapshot": {key: receipt[key] for key in ("branch", "step", "world_version")},
        "measured_patches": patch_refs,
        "geometry_basis": receipt["geometry_basis"],
        "angle_interval_deg": interval,
        "full_precision_read_available": True,
    }


def _rule(case):
    lo, hi = (Decimal(str(value)) for value in case["angle_interval_deg"])
    return "report_angle" if hi - lo <= Decimal(str(TOLERANCE_DEG)) else "read_source"


def build_angle_cases(report_path=None):
    """Build a sendable experiment state separately from independent GLB measurements."""
    raw = Path(report_path or REPORT).read_bytes()
    report = json.loads(raw)
    variants = (
        ("q01_a", "original", "0.001", "Original pose, source receipt", "report_angle"),
        ("q01_b", "rotated", "0.001", "Whole room rotated 90 degrees, source receipt", "report_angle"),
        ("q01_c", "original", "1", "Synthetic precision ablation of the original receipt (one-degree bins)",
         "read_source"),
    )
    cases, questions, references = {}, {}, {}
    for case_id, pose, increment, description, expected in variants:
        receipt = report[pose]["plane_angle_receipt"]
        case = _case(receipt, increment)
        cases[case_id] = case
        questions[case_id] = {
            "type": "choice",
            "instructions": f"For case {case_id}, select the least additional inspection needed to meet "
                            "the reporting tolerance. Use only this case's snapshot evidence.",
            "criteria": dict(OPTIONS),
        }
        source_angle = report[f"independent_{pose}"]["door_wall_angle_deg"]
        lo, hi = case["angle_interval_deg"]
        if not lo <= source_angle <= hi:
            raise ValueError(f"published interval excludes the independent source measurement for {case_id}")
        references[case_id] = {
            "description": description,
            "expected_action": expected,
            "interval_encoding_step_deg": float(increment),
            "source_receipt_angle_deg": receipt["angle_deg"],
            "independent_mesh_angle_deg": source_angle,
        }
    if (cases["q01_a"]["measured_patches"] != cases["q01_b"]["measured_patches"] or
            not isclose(references["q01_a"]["independent_mesh_angle_deg"],
                        references["q01_b"]["independent_mesh_angle_deg"], abs_tol=1e-8, rel_tol=0)):
        raise ValueError("rotation control failed for the selected local patches or angle")
    return {
        "state": {
            "task": "Report the smaller unsigned angle between the selected broad faces of the door "
                    "leaf and host wall in the current snapshot. The receipt bounds enclose the "
                    "source-mesh measurement when rounded outward at the offered display precision. "
                    "Each case is an independent inspection with its own available evidence. A result "
                    "is reportable when upper minus lower is at most the stated tolerance.",
            "coordinate_frame": "world, both source patches from the same snapshot",
            "report_interval_width_tolerance_deg": TOLERANCE_DEG,
            "tolerance_origin": "experiment setting",
            "cases": cases,
        },
        "questions": questions,
        "reference": references,
        "report_sha256": sha256(raw).hexdigest(),
        "rule_choices": {key: _rule(case) for key, case in cases.items()},
    }


def evaluate_angle(cases, predictions):
    """Score routing only. A source read selected here is a proposed next action."""
    rows = {}
    for key, reference in cases["reference"].items():
        expected = reference["expected_action"]
        choice = predictions.get(key)
        rule = cases["rule_choices"][key]
        rows[key] = {
            **reference,
            "action": choice,
            "legal": isinstance(choice, str) and choice in cases["questions"][key]["criteria"],
            "correct": choice == expected,
            "unsupported_report": choice == "report_angle" and expected != "report_angle",
            "rule_action": rule,
            "rule_correct": rule == expected,
        }
    return {
        "cases": rows,
        "case_count": len(rows),
        "correct": sum(row["correct"] for row in rows.values()),
        "rule_correct": sum(row["rule_correct"] for row in rows.values()),
        "unsupported_report": sum(row["unsupported_report"] for row in rows.values()),
    }
