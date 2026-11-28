"""Record or replay the Jev decision trials against frozen receipts and the official room."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from . import angle, gateway, motion, regions
from .chat_control import choose_region


HERE = Path(__file__).resolve().parent
CONTROL = "[c]gemini-3.8-flash"


def save(path, content):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(content, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(path)


class Trial:
    def __init__(self, mode, trace):
        self.mode = mode
        self.trace = trace
        self.records = json.loads(trace.read_text(encoding="utf-8")) if trace.exists() else {}

    def query(self, name, model, state, questions, *, ranked_pair=False):
        inputs = json.dumps([model, state, questions], sort_keys=True, separators=(",", ":")).encode()
        digest = sha256(inputs).hexdigest()
        if name in self.records:
            record = self.records[name]
            if record["input_sha256"] != digest:
                raise ValueError(f"{name}: state, questions or model changed; supply a fresh trace path")
        else:
            if self.mode == "replay":
                raise ValueError(f"{name}: missing recorded response")
            if model == gateway.MODEL:
                answers, receipt = gateway.decide(state, questions)
            else:
                result, receipt = choose_region(model, state, questions, ranked_pair=ranked_pair)
                answers = {"next_region": ({"choice": result[0], "ranking": result}
                                           if ranked_pair else {"choice": result})}
            record = {"input_sha256": digest, "receipt": receipt, "answers": answers}
            self.records[name] = record
            save(self.trace, self.records)
        if set(record["answers"]) != set(questions):
            raise ValueError(f"{name}: answers differ from the question set")
        for key, answer in record["answers"].items():
            candidates = questions[key]["criteria"]
            if answer["choice"] not in candidates:
                raise ValueError(f"{name}: choice outside current candidates")
            if ranked_pair:
                pair = answer["ranking"]
                if (len(pair) != 2 or pair[0] != answer["choice"] or pair[1] not in candidates
                        or pair[1] == pair[0]):
                    raise ValueError(f"{name}: invalid recorded ranking")
        return record["answers"]


def experiment(trial, control):
    report = {"decisions": {}, "regions": {}}
    for name, build, evaluate in (
        ("q01", angle.build_angle_cases, angle.evaluate_angle),
        ("q08", motion.build_motion_cases, motion.evaluate_motion),
    ):
        suite = build()
        answers = trial.query(name, gateway.MODEL, suite["state"], suite["questions"])
        predicted = {key: answer["choice"] for key, answer in answers.items()}
        report["decisions"][name] = {"source_report_sha256": suite["report_sha256"],
                                    **evaluate(suite, predicted)}

    for name in regions.VARIANTS:
        case = regions.build_case(name)
        result = {}
        for role, model in (("jev", gateway.MODEL), ("chat", control)):
            if not model:
                continue
            case.probe_walks.clear()
            first = trial.query(f"q09/{name}/{role}/1", model, *regions.request_parts(case))
            first_id = first["next_region"]["choice"]
            state, questions = regions.follow_up(case, first_id)
            second = trial.query(f"q09/{name}/{role}/2", model, state, questions)
            second_id = second["next_region"]["choice"]
            result[role] = {
                "first": regions.score_selection(case, [first_id]),
                "sequential": regions.score_pair(case, first_id, second_id),
            }
            if role == "jev":
                result[role]["first_response_top_2"] = regions.score_answers(case, first)["top_2"]
        if name == "fine" and control:
            pair = trial.query("q09/fine/chat/ranked_pair", control, *regions.request_parts(case),
                               ranked_pair=True)
            result["chat"]["ranked_pair_control"] = regions.score_selection(case, pair["next_region"]["ranking"])
        case.probe_walks.clear()
        result["baselines"] = regions.baselines(case)
        report["regions"][name] = result
    return report


def summary(report):
    for name, row in report["decisions"].items():
        print(f"{name}: Jev {row['correct']}/{row['case_count']}, rule {row['rule_correct']}/{row['case_count']}")
    for name, row in report["regions"].items():
        methods = {"interrupted_pixels": row["baselines"]["heuristic_sequential"],
                   "occupied_pixels": row["baselines"]["density_top_2"],
                   "oracle": row["baselines"]["oracle"]["top_2"]}
        methods.update({role: row[role]["sequential"] for role in ("jev", "chat") if role in row})
        print(name, {role: r["chair_faces_found"] for role, r in methods.items()},
              "of", row["baselines"]["full_walk"]["chair_faces_total"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("record", "replay"))
    parser.add_argument("--trace", type=Path, default=HERE / "trace.json")
    parser.add_argument("--out", type=Path, help="Optional output for local geometry scores")
    parser.add_argument("--control", default=CONTROL, help="Q09 chat comparator model, or 'none'")
    args = parser.parse_args()
    result = experiment(Trial(args.mode, args.trace), None if args.control == "none" else args.control)
    if args.out:
        save(args.out, result)
    summary(result)
