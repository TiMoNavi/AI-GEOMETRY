"""Resident query timings of the three semantically equivalent spatial layouts."""

from contextlib import closing
from hashlib import file_digest
from itertools import permutations
import json
from math import ceil
from pathlib import Path
import platform
from random import Random
import sqlite3
from statistics import median
import sys
from threading import RLock
from time import perf_counter_ns

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))

from angrid.persistence.store import BranchStore
from experiments.cube_kernel.hybrid import HybridTree
from experiments.cube_kernel.layout import PackedTree
from experiments.cube_kernel.query import clearance_at_least


NAMES = ("packed", "hybrid4", "hybrid8")
SEED = 381516
ROUNDS = 30
POINTS = 512


def prepare():
    datasets = {name: {} for name in NAMES}
    archives = {}
    for task in ("task07", "task09"):
        path = ROOT / "result" / task / "project.angrid"
        with path.open("rb") as stream:
            archives[task] = file_digest(stream, "sha256").hexdigest()
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            with closing(BranchStore()) as store:
                db.backup(store.db)
                for ref, part, raw in store.db.execute("SELECT asset_ref,part_id,tree FROM octree_parts"):
                    source = store.indexed_asset(ref, RLock(), part_ids=[part], include_surface=True)
                    tree = PackedTree.from_logical_tree(json.loads(raw), lambda d,m: source.read_node(part,d,m),
                                                        asset_ref=ref, part_id=part)
                    datasets["packed"][part] = tree
                    for name, bits in (("hybrid4", 2), ("hybrid8", 3)):
                        datasets[name][part] = HybridTree.from_packed(tree, brick_bits=bits)
    return datasets, archives


def sample_cost(invoke, rng, repeats=1):
    orders = list(permutations(NAMES))
    samples = {name: [] for name in NAMES}
    serial_orders = []
    expected = invoke("packed", 0)
    for name in NAMES:
        assert invoke(name, 0) == expected
    for i in range(ROUNDS):
        if i % len(orders) == 0:
            rng.shuffle(orders)
        order = orders[i % len(orders)]
        serial_orders.append(order)
        outputs = {}
        for name in order:
            start = perf_counter_ns()
            for _ in range(repeats):
                output = invoke(name, i)
            duration = perf_counter_ns() - start
            samples[name].append(duration / (1_000_000 * repeats))
            outputs[name] = output
        assert outputs["packed"] == outputs["hybrid4"] == outputs["hybrid8"]
    return {"equality_checks": ROUNDS, "per_sample_iterations": repeats, "order": serial_orders,
            "timings_ms": {k: {"p50": median(times), "p95": sorted(times)[ceil(.95 * len(times)) - 1],
                               "samples": times} for k, times in samples.items()}}


def read_points(tree, addresses):
    output = []
    for morton in addresses:
        cell = tree.resolve(tree.max_depth, morton)
        output.append((cell.depth, cell.morton, tree.state(cell), tree.face_ids(cell), tree.bounds(cell)))
    return output


def main():
    datasets, archives = prepare()
    rng = Random(SEED)
    result = {"seed": SEED, "rounds": ROUNDS, "points_per_batch": POINTS, "archives_sha256": archives,
              "python": sys.version, "platform": platform.platform(), "scope":
              "Resident single-thread Python object queries. Runtime includes result construction. Build, I/O, "
              "conversion and equivalence checking excluded. Each workload prewarmed. All six layout orders "
              "are used once per block of six rounds. Nearest-rank p95; one process and three archive parts.",
              "points": {}, "thresholds": {}}
    for part in ("A002", "A001", "surface"):
        domain = 8 ** datasets["packed"][part].max_depth
        addresses = [rng.sample(range(domain), POINTS) for _ in range(ROUNDS)]
        def points(name, index):
            return read_points(datasets[name][part], addresses[index])
        result["points"][part] = sample_cost(points, rng)
    cases = [("far_separation", "A002", "A001", "1", (5, 0, 0), 4096, 32, "certified"),
             ("solid_counterexample", "A002", "A001", "1", (0, 0, 0), 4096, 1, "excluded"),
             ("open_surface_budget", "surface", "surface", "0.001", (0, 0, 0), 32, 2, "unresolved")]
    for case, a, b, threshold, translation, budget, repeats, status in cases:
        def trial(name, _):
            return clearance_at_least(datasets[name][a], datasets[name][b], threshold,
                                      translation_b=translation, max_visits=budget)
        output = trial("packed", 0)
        assert output["status"] == status
        result["thresholds"][case] = {"receipt": output, "budget": budget, **sample_cost(trial, rng, repeats)}
    path = HERE / "query_cost.json"
    path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf8")
    for section in ("points", "thresholds"):
        for name, values in result[section].items():
            print(section, name, {k: (round(v["p50"], 4), round(v["p95"], 4))
                                  for k, v in values["timings_ms"].items()})


if __name__ == "__main__":
    main()
