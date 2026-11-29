"""Compare width-three socket searches with shared octree evidence and independent scoring."""

import argparse
from collections import Counter
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
from time import perf_counter

import numpy as np

from experiments.jev_gateway import gateway
from experiments.jev_gateway.run import save
from experiments.jev_recursive import fixture, recursive
from . import metrics, provider


HERE = Path(__file__).resolve().parent
WIDTH = 3
DEPTH = 3


class Trial:
    def __init__(self, mode, path):
        self.mode = mode
        self.path = path
        self.records = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        self.fresh = set()

    def query(self, key, method, state, questions):
        # Keep candidate order in the fingerprint; ordering is part of the observation.
        digest = sha256(json.dumps([gateway.MODEL, state, questions],
                                   separators=(",", ":"), allow_nan=False).encode()).hexdigest()
        if key not in self.records:
            if self.mode == "replay":
                raise ValueError(f"No recorded decision for {key}")
            send = provider.query if method == "noul" else gateway.decide
            answers, receipt = send(state, questions)
            self.records[key] = {"input_sha256": digest, "receipt": receipt, "answers": answers}
            save(self.path, self.records)
            self.fresh.add(key)
        record = self.records[key]
        if record["input_sha256"] != digest:
            raise ValueError(f"Input changed for {key}; use a separate trace for a new trial")
        if record["receipt"]["http"] != 200 or record["receipt"]["returned_model"] != gateway.MODEL:
            raise ValueError(f"Unusable model receipt for {key}")
        answers = record["answers"]
        if method == "noul":
            return provider.validate_answers(questions, answers)
        answer = answers["choose_child"]
        options = questions["choose_child"]["criteria"]
        if answer["type"] != "choice" or answer["choice"] not in options or set(answer["probabilities"]) != set(options):
            raise ValueError(f"Invalid recorded Choice for {key}")
        return answers


def rank_frontier(method, observation, trial, key):
    choices = observation.choices
    if len(choices) <= WIDTH:
        return list(choices), []
    if method == "rule":
        return recursive.baseline_ranking(observation, "sockets"), []
    if method == "choice":
        answer = trial.query(key, method, observation.state, observation.questions)["choose_child"]
        first = answer["choice"]
        rest = sorted((rid for rid in choices if rid != first),
                      key=lambda rid: (-answer["probabilities"][rid], choices[rid]))
        return [first, *rest], [key]
    questions = provider.questions_for(observation.state)
    answers = trial.query(key, method, observation.state, questions)
    scores = {rid: max(answers[f"{rid}_wall"]["noul"], answers[f"{rid}_floor"]["noul"])
              for rid in choices}
    return sorted(choices, key=lambda rid: (-scores[rid], choices[rid])), [key]


def search(index, pose, method, trial):
    parents = [(0, 0)]
    levels = []
    started = perf_counter()
    for depth in range(1, DEPTH + 1):
        before = perf_counter()
        observation = recursive.observe_frontier(index, parents, "sockets", seed=17)
        observation_seconds = perf_counter() - before
        key = f"{pose}/{method}/{depth}"
        ranking, calls = rank_frontier(method, observation, trial, key)
        selected = sorted(observation.choices[rid] for rid in ranking[:WIDTH])
        if any(d != depth or (d - 1, m >> 3) not in parents for d, m in selected):
            raise ValueError("Selected child outside the current frontier")
        levels.append({
            "depth": depth, "parents": parents, "candidate_count": len(observation.choices),
            "candidates": observation.choices, "ranking": ranking, "calls": calls,
            "cells": [{"address": addr, "bounds_m": recursive.node_bounds(index, addr)} for addr in selected],
            "node_visits": observation.visits, "node_reads": observation.reads,
            "observation_seconds": observation_seconds,
        })
        parents = selected
        if not parents:
            break
    elapsed = perf_counter() - started
    calls = [key for step in levels for key in step["calls"]]
    wall = elapsed if all(key in trial.fresh for key in calls) else None
    return {"levels": levels, "live_search_seconds": wall}


def platform_pose(sample, name):
    if name == "original":
        return sample
    if name == "yaw90":
        rotation = np.array([[0, -1, 0], [1, 0, 0], [0, 0, 1]])
    elif name == "yaw45":
        q = np.sqrt(0.5)
        rotation = np.array([[q, -q, 0], [q, q, 0], [0, 0, 1]])
    else:
        raise ValueError(name)
    return replace(sample, objects={rid: triangles @ rotation.T for rid, triangles in sample.objects.items()},
                   centers={role: {label: point @ rotation.T for label, point in group.items()}
                            for role, group in sample.centers.items()})


def cutoff_audit(step, answers, index, groups, centers):
    """Post hoc range of reachable centers for all legal ways to resolve a score tie."""
    scores = {rid: max(answers[f"{rid}_wall"]["noul"], answers[f"{rid}_floor"]["noul"])
              for rid in step["candidates"]}
    cutoff = scores[step["ranking"][WIDTH - 1]]
    fixed = 0
    tied = {}
    slots = WIDTH
    for rid, address in step["candidates"].items():
        if scores[rid] < cutoff:
            continue
        count = recursive.score_node(index, tuple(address), groups, centers)["centers_inside"]
        if scores[rid] == cutoff:
            tied[rid] = count
        else:
            fixed += count
            slots -= 1
    counts = sorted(tied.values())
    return {"cutoff": cutoff, "tied_center_counts": tied, "slots_for_ties": slots,
            "possible_center_range": [fixed + sum(counts[:slots]), fixed + sum(counts[-slots:])]}


def experiment(trial):
    sample = fixture.build_fixture(17)
    report = {"source_sha256": sample.source_sha256, "model": gateway.MODEL,
              "width": WIDTH, "depth": DEPTH, "poses": {}}
    for pose, methods in (("original", ("choice", "noul", "rule")),
                          ("yaw90", ("rule", "noul", "choice")), ("yaw45", ("noul", "rule", "choice"))):
        posed = platform_pose(sample, pose)
        index = recursive.build_tree(posed.objects[posed.role_ids["platform"]])
        # Finish the searches before looking up any reference labels.
        runs = {method: search(index, pose, method, trial) for method in methods}
        groups, centers = posed.features["platform"], posed.centers["platform"]
        for method, run in runs.items():
            run["metrics"] = metrics.evaluate(index, posed, run["levels"], receipts=trial.records)
            for step in run["levels"]:
                addresses = [cell["address"] for cell in step["cells"]]
                step["reference_centers_retained"] = (
                    recursive.score_nodes(index, addresses, groups, centers)["centers_inside"] if addresses else 0)
                if method == "noul" and step["calls"]:
                    answers = trial.records[step["calls"][0]]["answers"]
                    step["noul_cutoff_audit"] = cutoff_audit(step, answers, index, groups, centers)
            used = [trial.records[key]["receipt"] for s in run["levels"] for key in s["calls"]]
            run["metrics"]["total_tokens"] = sum(r["usage"]["total_tokens"] for r in used)
        oracle = recursive.best_depth3(index, groups, centers)["best_three"]
        report["poses"][pose] = {"methods": runs, "tree_build_seconds": index.build_seconds,
                                 "best_three_by_surface_area": oracle}
    keys = [key for case in report["poses"].values() for method in case["methods"].values()
            for level in method["levels"] for key in level["calls"]]
    usage = Counter()
    for key in keys:
        usage.update(trial.records[key]["receipt"]["usage"])
    report["requests"] = len(keys)
    report["usage"] = dict(usage)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("record", "replay"))
    parser.add_argument("--trace", type=Path, default=HERE / "trace.json")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    results = experiment(Trial(args.mode, args.trace))
    if args.out:
        save(args.out, results)
    for pose, case in results["poses"].items():
        for method, run in case["methods"].items():
            m = run["metrics"]
            print(f"{pose} {method}: centers {m['centers_inside']}/3, area {m['target_area_fraction']:.1%}, "
                  f"false positives {m['false_positive_count']}, reads {m['node_reads']}, model {m['model_seconds']:.3f}s")
