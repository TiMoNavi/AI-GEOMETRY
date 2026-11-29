"""Record or replay anonymous object grounding and three-level octree searches."""

import argparse
from collections import Counter
from dataclasses import replace
from pathlib import Path
from time import perf_counter

import numpy as np

from experiments.jev_gateway.gateway import MODEL
from experiments.jev_gateway.run import Trial, save

from . import fixture, identity, recursive


HERE = Path(__file__).resolve().parent
TARGETS = {"rocket": "pegs", "platform": "sockets"}


def identify(trial):
    scores = {}
    official = fixture.build_fixture()
    for label, seed, omitted in (
        ("original", 17, ()), ("relabelled", 29, ()),
        ("new_ids", 23, ()), ("no_rocket", 17, ("rocket",)),
    ):
        sample = official if seed == 17 else fixture.build_fixture(seed)
        state, questions = identity.build_identity(sample, omitted)
        formats = {"identity": (state, questions)}
        if label != "relabelled":
            formats["bound"] = identity.build_bound_identity(sample, omitted)
        for encoding, arguments in formats.items():
            key = f"{encoding}/{label}"
            answers = trial.query(key, MODEL, *arguments)
            choices = {role: reply["choice"] for role, reply in answers.items()}
            scores[key] = identity.identity_scores(sample, state, choices)
    return official, scores


def select_regions(trial, index, request_prefix, kind, width, method):
    parents = [(0, 0)]
    levels = []
    for depth in range(1, 4):
        observed_at = perf_counter()
        obs = recursive.observe_frontier(index, parents, kind)
        observation_seconds = perf_counter() - observed_at
        key = None
        if len(obs.choices) <= width:
            selected = list(obs.choices)
        elif method == "rule":
            selected = recursive.baseline_ranking(obs, kind)[:width]
        else:
            suffix = "-".join(str(m) for _, m in parents)
            key = f"{request_prefix}/{kind}/d{depth}/p{suffix}"
            answer = trial.query(key, MODEL, obs.state, obs.questions)["choose_child"]
            # Use returned Choice first. Spatial order breaks ties in the remaining probabilities.
            first = answer["choice"]
            rest = sorted((rid for rid in obs.choices if rid != first),
                          key=lambda rid: (-answer["probabilities"][rid], obs.choices[rid]))
            selected = [first, *rest][:width]
        children = sorted(obs.choices[rid] for rid in selected)
        if any((d - 1, m >> 3) not in parents or d != depth for d, m in children):
            raise ValueError("Selected child does not belong to the open frontier")
        cells = [{"address": list(child), "bounds_m": recursive.node_bounds(index, child)}
                 for child in children]
        levels.append({"depth": depth, "parents": parents, "candidate_count": len(obs.choices),
                       "calls": [key] if key else [], "cells": cells, "node_visits": obs.visits,
                       "node_reads": obs.reads, "observation_seconds": observation_seconds})
        parents = children
        if not parents:
            break
    return {"levels": levels, "complete_three_levels": bool(parents) and len(levels) == 3}


class Search:
    def __init__(self, trial, sample, prefix="cells"):
        self.trial = trial
        self.sample = sample
        self.prefix = prefix
        self.indices = {}
        self.runs = {}

    def run(self, object_id, role, width, method):
        if object_id not in self.indices:
            self.indices[object_id] = recursive.build_tree(self.sample.objects[object_id])
        key = (object_id, role, width, method)
        if key not in self.runs:
            self.runs[key] = select_regions(self.trial, self.indices[object_id], f"{self.prefix}/{object_id}",
                                            TARGETS[role], width, method)
        return self.runs[key]

    def score(self, object_id, role, run):
        if object_id != self.sample.role_ids[role] or not run["complete_three_levels"]:
            return {"features_touched": 0, "features_complete": 0, "centers_inside": 0,
                    "target_area_fraction": 0.0}
        addresses = [cell["address"] for cell in run["levels"][-1]["cells"]]
        return recursive.score_nodes(self.indices[object_id], addresses, self.sample.features[role],
                                     self.sample.centers[role])


def known_object_trials(search, widths):
    sample = search.sample
    localization = {}
    for role in TARGETS:
        object_id = sample.role_ids[role]
        methods = {}
        for method in ("jev", "rule"):
            for width in widths:
                run = search.run(object_id, role, width, method)
                methods[f"{method}_{width}"] = {**run, "evaluation": search.score(object_id, role, run)}
        index = search.indices[object_id]
        localization[role] = {
            "object_id": object_id, "methods": methods, "tree_depth": index.tree["max_depth"],
            "root_size_m": index.tree["root_size_m"], "tree_build_seconds": index.build_seconds,
            "full_walk": recursive.full_walk_cost(index),
            "best_single_depth3": recursive.best_depth3(index, sample.features[role], sample.centers[role]),
        }
    return localization


def experiment(trial):
    sample, identities = identify(trial)
    search = Search(trial, sample)
    chains = {}
    for encoding in ("identity", "bound"):
        chains[encoding] = {}
        for role in TARGETS:
            object_id = identities[f"{encoding}/original"][role]["choice"]
            run = (search.run(object_id, role, 1, "jev") if object_id in sample.objects
                   else {"levels": [], "complete_three_levels": False})
            chains[encoding][role] = {
                "chosen_object": object_id, "correct_object": object_id == sample.role_ids[role],
                **run, "evaluation": search.score(object_id, role, run),
            }

    original = known_object_trials(search, (1, 3))
    # Rotate the actual input vertices and independently rotate the private reference points.
    # Rebuild the octree, so the observer receives fresh evidence at every child.
    rotation = np.array([[0, -1, 0], [1, 0, 0], [0, 0, 1]])
    turned = replace(sample, objects={rid: mesh @ rotation.T for rid, mesh in sample.objects.items()},
                     centers={role: {key: point @ rotation.T for key, point in group.items()}
                              for role, group in sample.centers.items()})
    yaw90 = known_object_trials(Search(trial, turned, prefix="turned_cells"), (1,))

    usage = Counter()
    for record in trial.records.values():
        usage.update(record["receipt"]["usage"])
    return {"source_sha256": sample.source_sha256, "model": MODEL, "identity": identities,
            "end_to_end_top1": chains, "localization": {"original": original, "yaw90": yaw90},
            "successful_distinct_requests": len(trial.records), "usage": dict(usage),
            "api_seconds": round(sum(r["receipt"]["seconds"] for r in trial.records.values()), 3)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("record", "replay"))
    parser.add_argument("--trace", type=Path, default=HERE / "trace.json")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    result = experiment(Trial(args.mode, args.trace))
    if args.out:
        save(args.out, result)
    for label, roles in result["identity"].items():
        print(label, sum(row["correct"] for row in roles.values()), "/", len(roles))
    for role, item in result["localization"]["original"].items():
        for method, run in item["methods"].items():
            score = run["evaluation"]
            print(role, method, f"area {score['target_area_fraction']:.1%}, centers {score['centers_inside']}/3")
