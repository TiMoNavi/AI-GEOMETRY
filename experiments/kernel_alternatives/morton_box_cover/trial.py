"""Compare local-box covers with dense Morton enumeration in real tool calls."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import platform
import sqlite3
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))
from angrid.application.session import Session
from angrid.geometry.queries import cell_selection as cells


COVER = cells.regions_covering_local_box
MODES = ("dense", "production")
TOOLS = {"geometry-select-cells", "geometry-measure-cells"}


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def microbench():
    tree = {"origin_m": [0, 0, 0], "root_size_m": 64, "max_depth": 6}
    cases = {"aligned": [[0, 0, 0], [32, 32, 32]], "irregular": [[3.1, 4.7, 1.25], [38.5, 31, 28]],
             "thin": [[.1, 5.25, 2], [63.1, 5.75, 62]], "tiny": [[.1, .1, .1], [.9, .9, .9]]}
    results = {}
    for name, box in cases.items():
        timings = {m: [] for m in MODES}
        counts = {}
        reference = cells.normalize_regions(COVER(tree, box, 6), 6)
        for i in range(11):
            for mode in MODES if i % 2 == 0 else reversed(MODES):
                start = perf_counter_ns()
                cover = COVER(tree, box, 6, canonical=(mode == "production"))
                normalized = cells.normalize_regions(cover, 6)
                elapsed = perf_counter_ns() - start
                assert normalized == reference
                counts[mode] = len(cover)
                timings[mode].append(elapsed / 1e6)
                del cover, normalized
        results[name] = {"box": box, "emitted": counts, "canonical_count": len(reference),
                         "cover_sha256": digest(reference), "ms": timings, "median_ms": {m: median(v) for m,v in timings.items()}}
    return results


def history_inputs():
    groups = {}
    for history in sorted((ROOT / "result").glob("task*/calls.json")):
        for call in json.loads(history.read_bytes()):
            if call["tool"] in TOOLS and call["status"] == "ok" and "local_box_m" in call["args"]:
                groups.setdefault(history.parent.name, []).append(
                    (str(call["id"]), call["tool"], call["args"], "archived"))
    return groups


def fixture_cases(path):
    with closing(sqlite3.connect(path)) as db:
        row, = db.execute("SELECT tree FROM octree_parts WHERE part_id='surface' LIMIT 1").fetchone()
    tree = json.loads(row)
    # Keep each plane inside the first and last intended cell, away from binary roundoff at a grid face.
    pitch = tree["root_size_m"] / 64
    box = [[o + pitch * t for o in tree["origin_m"]] for t in (.25, 31.75)]
    args = {"branch": "main", "step": 1, "entity_id": "scene09", "part_id": "surface", "depth": 6,
            "scan_scope": "local", "local_box_m": box, "max_nodes": 32}
    return [("bounded_select", "geometry-select-cells", args, "constructed"),
            ("bounded_measure", "geometry-measure-cells", args, "constructed")]


def replay_one(session, name, args, mode):
    def intercept(tree, box, depth, **opts):
        if mode == "dense":
            opts["canonical"] = False
        return COVER(tree, box, depth, **opts)

    with patch.object(cells, "regions_covering_local_box", intercept):
        start = perf_counter_ns()
        reply = session.invoke(name, args)
        elapsed = (perf_counter_ns() - start) / 1e6
    assert reply["status"] == "ok", reply
    result = reply["result"]
    return digest(result), elapsed, len(result["operation_trace"]["events"])


def replay(path, cases):
    out = {}
    for label, tool, args, source in cases:
        values = {m: [] for m in MODES}
        expected = None
        for i in range(7):
            for mode in MODES if i % 2 == 0 else reversed(MODES):
                with closing(Session.from_record(None, db_path=path)) as session:
                    got, elapsed, events = replay_one(session, tool, args, mode)
                if expected is None:
                    expected = got
                assert got == expected, (tool, label, mode, got, expected)
                values[mode].append(elapsed)
        out[label] = {"tool": tool, "source": source, "args": args, "result_sha256": expected, "events": events,
                      "ms": values, "median_ms": {m: median(v) for m,v in values.items()}}
    return out


def main():
    groups = history_inputs()
    groups.setdefault("task09", [])
    data = {"python": sys.version, "platform": platform.platform(), "preparation": microbench(), "projects": {}}
    with TemporaryDirectory() as directory:
        for task, cases in groups.items():
            archive = ROOT / "result" / task / "project.angrid"
            path = Path(directory) / (task + ".angrid")
            with closing(sqlite3.connect(archive.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as src:
                with closing(sqlite3.connect(path)) as target:
                    src.backup(target)
            if task == "task09":
                cases = [*cases, *fixture_cases(path)]
            data["projects"][task] = {"archive_sha256": sha256(archive.read_bytes()).hexdigest(),
                                      "cases": replay(path, cases)}
    (HERE / "results.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    for name, record in data["preparation"].items():
        print(name, record["emitted"], record["median_ms"])
    for task, record in data["projects"].items():
        for label, r in record["cases"].items():
            print(task, label, r["median_ms"], r["events"])


if __name__ == "__main__":
    main()
