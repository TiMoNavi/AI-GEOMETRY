"""Use the shared Jev candidate interface on two objects' octree frontiers."""

import argparse
from collections import Counter
import json
from pathlib import Path
from time import perf_counter

from experiments.jev_gateway import gateway
from experiments.jev_gateway.run import save
from experiments.jev_recursive import fixture, recursive
from .feature import DEPTH, WIDTH, rotation_z
from .rank import Recording, select


PREDICATES = {
    "sockets": "The region contains some of the interior wall or floor of a recess below the top deck.",
    "pegs": "The region contains some of a localized foot protruding downward from the body's underside.",
}


def search(index, target, case, method, recording):
    parents = [(0, 0)]
    levels = []
    for depth in range(1, DEPTH + 1):
        start = perf_counter()
        observed = recursive.observe_frontier(index, parents, target, seed=17)
        elapsed = perf_counter() - start
        options = observed.choices
        key = None
        if len(options) <= WIDTH:
            chosen = list(options)
        elif method == "current_height_rule":
            chosen = recursive.baseline_ranking(observed, target)[:WIDTH]
        else:
            # Keep the physical observations and ordering, changing only the
            # representation from rows with an ID field to an ID-keyed mapping.
            state = dict(observed.state)
            state["candidates"] = {row["id"]: {k: v for k, v in row.items() if k != "id"}
                                   for row in observed.state["candidates"]}
            step_name = f"{case}/depth{depth}"
            chosen = select(recording, step_name, method, state, {"match": PREDICATES[target]},
                            limit=WIDTH, allow_absent=False)["match"]
            key = f"{step_name}/{method}"
        addresses = sorted(options[rid] for rid in chosen)
        if len(set(addresses)) != min(WIDTH, len(options)) or any(
                d != depth or (d-1, m >> 3) not in parents for d, m in addresses):
            raise ValueError("Invalid selection for this frontier")
        levels.append({"depth": depth, "parent_addresses": parents, "candidates": options,
                       "addresses": addresses, "selected_ids": chosen, "request": key,
                       "node_reads": observed.reads, "node_visits": observed.visits,
                       "observation_seconds": elapsed})
        parents = addresses
        if not parents:
            break
    return levels


def evaluate(index, groups, centers, levels, records):
    cells = levels[-1]["addresses"]
    if cells:
        quality = recursive.score_nodes(index, cells, groups, centers)
        false_positives = sum(recursive.score_node(index, cell, groups)["target_area_fraction"] == 0
                              for cell in cells)
    else:
        quality = {"centers_inside": 0, "features_complete": 0, "target_area_fraction": 0}
        false_positives = 0
    keys = [step["request"] for step in levels if step["request"] is not None]
    usage = Counter()
    for key in keys:
        usage.update(records[key]["receipt"]["usage"])
    return {
        "centers_inside": quality["centers_inside"], "features_complete": quality["features_complete"],
        "target_area_fraction": quality["target_area_fraction"], "false_positive_count": false_positives,
        "node_reads": sum(step["node_reads"] for step in levels),
        "node_visits": sum(step["node_visits"] for step in levels),
        "request_count": len(keys), "gateway_seconds": sum(records[k]["receipt"]["seconds"] for k in keys),
        "observation_seconds": sum(step["observation_seconds"] for step in levels),
        "total_tokens": usage["total_tokens"],
    }


def run(recording):
    sample = fixture.build_fixture(17)
    cases = []
    for role, target in (("platform", "sockets"), ("rocket", "pegs")):
        for degrees in (30, 75):
            rotation = rotation_z(degrees)
            triangles = sample.objects[sample.role_ids[role]] @ rotation.T
            index = recursive.build_tree(triangles)
            case = f"{role}/yaw{degrees}"
            paths = {method: search(index, target, case, method, recording)
                     for method in ("current_height_rule", "choice", "noul")}
            groups = sample.features[role]
            centers = {key: point @ rotation.T for key, point in sample.centers[role].items()}
            methods = {method: {"levels": levels, "metrics": evaluate(index, groups, centers, levels,
                                                                       recording.records)}
                       for method, levels in paths.items()}
            cases.append({"role": role, "target": target, "yaw_deg": degrees, "methods": methods,
                          "cell_width_m": index.tree["root_size_m"] / (1 << DEPTH),
                          "build_seconds": index.build_seconds})
    return {"source_sha256": sample.source_sha256, "model": gateway.MODEL, "depth": DEPTH,
            "width": WIDTH, "predicates": PREDICATES, "cases": cases}


if __name__ == "__main__":
    here = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("record", "replay"))
    parser.add_argument("--trace", type=Path, default=here/"frontier-trace.json")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.out and args.out.resolve() == args.trace.resolve():
        parser.error("Use distinct trace and report paths")
    report = run(Recording(args.trace, args.mode))
    if args.out:
        save(args.out, report)
    else:
        print(json.dumps(report, indent=2))
