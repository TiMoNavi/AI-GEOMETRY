"""Replay archived whole-part volume calls with legacy and summary-equipped part headers."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import platform
from shutil import copyfile
import sqlite3
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from angrid.application.session import Session
from angrid.geometry.assets.volume import root_volume_summary
from angrid.persistence.store import BranchStore


def timed(fn, *args):
    start = perf_counter()
    result = fn(*args)
    return result, (perf_counter() - start) * 1000


def run():
    source = ROOT / "result/task03"
    calls = {c["id"]: c for c in json.loads((source / "calls.json").read_bytes()) if c["id"] in (5471, 5475)}
    output = {"python": sys.version, "platform": platform.platform(), "cases": []}
    with TemporaryDirectory() as folder:
        folder = Path(folder)
        original = folder / "legacy.angrid"
        with closing(sqlite3.connect((source / "project.angrid").as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            with closing(sqlite3.connect(original)) as destination:
                db.backup(destination)
        updated = folder / "summary.angrid"
        copyfile(original, updated)
        for call in calls.values():
            args = call["args"]
            selection = args["selection"]
            with closing(BranchStore(updated)) as store:
                asset = store.get_asset(selection["asset_ref"])
                part = next(p for p in asset["parts"] if p["part_id"] == selection["part_id"])
                times = [timed(root_volume_summary, part["octree"])[1] for _ in range(11)]
                summary = root_volume_summary(part["octree"])
                count_bytes = len(json.dumps({"indexed_root_volume": summary}, separators=(",", ":"))) - 1
                # Replay the existing index registration on this temporary copy only.
                store._index_query_metadata(asset)
            data = {"id": call["id"], "args": args, "summary": summary, "added_header_bytes": count_bytes,
                    "summary_build_ms": times, "summary_build_median_ms": median(times), "samples": {}}
            oracle = None
            for index in range(5):
                for name, path in ([("legacy", original), ("summary", updated)][::1 if index % 2 == 0 else -1]):
                    with closing(Session.from_record(None, db_path=path)) as session:
                        for mode in ["cold"] + (["warm"] * 7 if index == 4 else []):
                            resp, ms = timed(session.invoke, call["tool"], args)
                            assert resp["status"] == "ok", resp.get("error")
                            result = dict(resp["result"])
                            reads = result.pop("geometry_reads")
                            nodes = result.pop("visited_nodes_total")
                            assert result.pop("visited_nodes_this_page") == reads["indexed_node_lookups"] == nodes
                            assert result.pop("volume_summary_used", False) == (name == "summary")
                            assert nodes == (0 if name == "summary" else summary["node_count"])
                            assert result["volume_interval_m3"] == call["result"]["volume_interval_m3"]
                            assert result["uncertain_leaf_count"] == call["result"]["uncertain_leaf_count"]
                            assert reads["source_blob_reads"] == reads["indexed_surface_face_reads"] == 0
                            if oracle is None:
                                oracle = result
                            assert result == oracle
                            data["samples"].setdefault(name + "_" + mode, []).append(ms)
            data["reported_evidence"] = oracle
            data["semantic_sha256"] = sha256(json.dumps(oracle, sort_keys=True).encode()).hexdigest()
            data["median_ms"] = {key: median(values) for key, values in data["samples"].items()}
            output["cases"].append(data)
    return output


if __name__ == "__main__":
    report = run()
    Path(__file__).with_name("results.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    for case in report["cases"]:
        print(case["id"], case["median_ms"], case["summary_build_median_ms"], case["added_header_bytes"])
