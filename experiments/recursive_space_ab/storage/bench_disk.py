"""Benchmark new SQLite file connections and resident application caches."""

import argparse
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import platform
import shutil
import sqlite3
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from bench import BranchStore, HERE, PointReader, ROOT, RangeReader, stats, time_query, workloads


def measure_file(path, ref, part, key, tree, addresses, expected, repetitions):
    conditions = ("open_to_first", "resident_fresh", "resident_repeat")
    samples = {arm: {condition: [] for condition in conditions} for arm in ("point", "range")}
    arms = [("point", PointReader), ("range", RangeReader)]
    for i in range(repetitions):
        for arm, ctor in (arms if i % 2 == 0 else reversed(arms)):
            started = perf_counter_ns()
            with closing(BranchStore(path)) as store:
                reader = ctor(store, ref, part, key, tree)
                result = reader.batch(addresses)
                samples[arm]["open_to_first"].append((perf_counter_ns() - started) / 1e6)
                assert result == expected
                store._clear_geometry_cache()
                reader = ctor(store, ref, part, key, tree)
                for condition in ("resident_fresh", "resident_repeat"):
                    elapsed, result = time_query(reader, addresses)
                    samples[arm][condition].append(elapsed)
                    assert result == expected
    return {"addresses": len(addresses), "mismatches": 0,
            "latency": {arm: {key: stats(v) for key, v in modes.items()} for arm, modes in samples.items()}}


def run(repetitions):
    report = {"utc": datetime.now(timezone.utc).isoformat(), "python": platform.python_version(),
              "sqlite": sqlite3.sqlite_version, "platform": platform.platform(), "seed": 731,
              "repetitions": repetitions, "cache_scope": "new connection or application cache, OS cache uncontrolled",
              "archives": {}}
    # Place the temporary database on the same filesystem as the experiment.
    with TemporaryDirectory(prefix="file-samples-", dir=HERE) as tmp:
        for task in ("task07", "task09"):
            archive = ROOT / "result" / task / "project.angrid"
            path = Path(tmp) / (task + ".sqlite3")
            shutil.copyfile(archive, path)
            info = {"sha256": sha256(archive.read_bytes()).hexdigest(), "parts": {}}
            report["archives"][task] = info
            with closing(BranchStore(path)) as store:
                parts = list(store.db.execute("SELECT id,asset_ref,part_id,tree FROM octree_parts ORDER BY id"))
            for key, ref, part, raw in parts:
                tree = json.loads(raw)
                cases, _ = workloads(tree["max_depth"])
                info["parts"][part] = {"asset": ref, "cases": {}}
                for name, addresses in cases.items():
                    with closing(BranchStore(path)) as store:
                        expected = PointReader(store, ref, part, key, tree).batch(addresses)
                    info["parts"][part]["cases"][name] = measure_file(
                        path, ref, part, key, tree, addresses, expected, repetitions)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repetitions", type=int, default=21)
    parser.add_argument("--output", type=Path, default=HERE / "results-disk.json")
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("--repetitions must be positive")
    report = run(args.repetitions)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(args.output)
