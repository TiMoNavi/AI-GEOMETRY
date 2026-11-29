"""Reproduce the three Task 10 motion queries from their recorded session."""

import argparse
import gc
import json
import platform
import shutil
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import get_clock_info, perf_counter_ns

FOLDER = Path(__file__).resolve().parent
sys.path.insert(0, str(FOLDER.parents[1]))

from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.world import read_json


METHODS = ("full_traversal", "envelope_enabled")
CACHE_NAMES = ("_cached_node", "_block_ranges", "_block_profile")
READ_METRICS = (
    "indexed_node_lookups", "indexed_node_db_reads", "planar_block_node_reads",
    "planar_block_directory_db_reads", "planar_block_profile_db_reads",
    "indexed_surface_face_reads", "source_blob_reads", "source_triangle_reads",
)


def run(document_copy, initial, case, method, expected):
    with closing(Session(initial, db_path=document_copy)) as session:
        cache_sizes = {
            name: getattr(session._store, name).cache_info().currsize for name in CACHE_NAMES
        }
        if any(cache_sizes.values()):
            raise ValueError(f"Case {case['id']} did not start with empty caches: {cache_sizes}")
        if method == "full_traversal":
            session._separated_motion_pairs = lambda *args, **kwargs: {}
        gc.collect()
        start = perf_counter_ns()
        reply = session.invoke(case["tool"], case["original_args"])
        end = perf_counter_ns()
        if reply["status"] != "ok":
            raise ValueError(f"Case {case['id']} failed: {reply.get('error')}")
        result = reply["result"]
        pair, = result["pairs"]
        reads = result["geometry_reads"]
        prefix = "before" if method == "full_traversal" else "after"
        actual = {
            "predicates": {name: pair[name] for name in expected},
            "status": result["status"],
            "node_lookups": reads["indexed_node_lookups"],
            "pair_tests": result["pair_tests"],
            "source_triangle_reads": result["source_triangle_reads"],
        }
        required = {
            "predicates": expected,
            "status": case[f"{prefix}_status"],
            "node_lookups": case[f"{prefix}_node_lookups"],
            "pair_tests": case[f"{prefix}_pair_tests"],
            "source_triangle_reads": 0,
        }
        for key, value in actual.items():
            if value != required[key]:
                raise ValueError(f"Case {case['id']} {method} {key}: {value!r} != {required[key]!r}")
        return {
            "method": method,
            "duration_ms": (end - start) / 1e6,
            "node_lookups": actual["node_lookups"],
            "pair_tests": actual["pair_tests"],
            "reads": {key: reads[key] for key in READ_METRICS if key in reads},
            "stop_reason": pair["stop_reason"],
            "pre_call_app_cache_sizes": cache_sizes,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pairs", type=int, default=5, help="Measured pairs per query (default: 5)")
    parser.add_argument("--output", type=Path, help="Save to a new JSON file (default: stdout)")
    args = parser.parse_args()
    if args.pairs < 1:
        parser.error("--pairs must be positive")
    if args.output is not None and args.output.exists():
        parser.error(f"output already exists: {args.output}")

    document = FOLDER / "task10-motion.angrid"
    reference = json.loads((FOLDER / "task10-motion-benchmark.json").read_text("utf-8"))
    replay = json.loads((FOLDER / "task10-motion-replay.json").read_text("utf-8"))
    document_hash = reference["record"]["document_sha256"]
    if sha256(document.read_bytes()).hexdigest() != document_hash:
        raise ValueError(f"Snapshot hash does not match the timing record: {document}")
    cases = {item["id"]: item for item in replay["results"]}
    case_ids = (15, 18, 20)
    expected = reference["matching_predicates"]
    initial = read_json(EMPTY_WORLD)
    measurements = {k: [] for k in case_ids}
    started = datetime.now(timezone.utc).isoformat()
    with TemporaryDirectory(prefix="angrid-task10-motion-") as tmp:
        def measure(case_id, method, round_label):
            target = Path(tmp) / f"{round_label}-{case_id}-{method}.angrid"
            shutil.copyfile(document, target)
            return run(target, initial, cases[case_id], method, expected[str(case_id)])

        for case_id in case_ids:
            for method in reversed(METHODS):
                measure(case_id, method, "warmup")
        for n in range(args.pairs):
            for slot in range(len(case_ids)):
                index = (slot + n) % len(case_ids)
                case_id = case_ids[index]
                order = METHODS[::-1] if (n + index) % 2 else METHODS
                runs = [measure(case_id, method, n) for method in order]
                measurements[case_id].append({"repeat": n + 1, "runs": runs})

    summaries = {}
    for case_id, rounds in measurements.items():
        summary = {"status": expected[str(case_id)]["status"]}
        for method in METHODS:
            rows = [r for pair in rounds for r in pair["runs"] if r["method"] == method]
            times = [r["duration_ms"] for r in rows]
            summary[method] = {
                "median_ms": median(times), "min_ms": min(times), "max_ms": max(times),
                "node_lookups": sorted({r["node_lookups"] for r in rows}),
                "pair_tests": sorted({r["pair_tests"] for r in rows}),
            }
        summaries[case_id] = summary
    report = {
        "start_utc": started, "end_utc": datetime.now(timezone.utc).isoformat(),
        "document_sha256": document_hash, "measured_pairs_per_case": args.pairs,
        "warmup_calls_excluded": 2 * len(case_ids),
        "environment": {
            "python": platform.python_version(), "platform": platform.platform(),
            "sqlite": sqlite3.sqlite_version, "clock": get_clock_info("perf_counter").implementation,
        },
        "all_predicates_and_counters_match_reference": True, "summaries": summaries,
        "matching_predicates": expected, "measurements": measurements,
    }
    output = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.output is None:
        sys.stdout.write(output)
    else:
        with args.output.open("x", encoding="utf-8") as stream:
            stream.write(output)


if __name__ == "__main__":
    main()
