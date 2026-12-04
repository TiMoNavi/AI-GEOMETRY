"""Replay shared leaf evidence against independent SQLite rows and archived public calls."""

from contextlib import ExitStack, closing, contextmanager
import gc
import hashlib
import json
from pathlib import Path
import platform
import sqlite3
from statistics import median
import sys
from tempfile import TemporaryDirectory
from threading import RLock
from time import perf_counter_ns
import tracemalloc
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))
from angrid.application.session import Session
from angrid.persistence.store import BranchStore


MODES = ("per_address", "shared_leaf")
TOOLS = {"geometry-read-cell-surface", "geometry-measure-section", "geometry-inspect-planar-patch"}


@contextmanager
def reader_mode(store, mode):
    with ExitStack() as changes:
        if mode == "per_address":
            def decode(part, state, encoded):
                return {"state": state, "surface_refs": json.loads(encoded)}

            changes.enter_context(patch.object(store, "_surface_leaf", decode))
            changes.enter_context(patch.object(store, "_node_for_reader", store._cached_node))
        yield


def scan(read, name, addresses):
    for depth, morton in addresses:
        read(name, depth, morton)


def leaf_trial(path, asset_ref, name, addresses, mode, measure_memory):
    with closing(BranchStore(path)) as store, reader_mode(store, mode):
        view = store.indexed_asset(asset_ref, RLock(), part_ids=[name], include_surface=True)
        if measure_memory:
            gc.collect()
            tracemalloc.start()
            try:
                before = tracemalloc.get_traced_memory()[0]
                scan(view.read_node, name, addresses)
                gc.collect()
                retained = tracemalloc.get_traced_memory()[0] - before
            finally:
                tracemalloc.stop()
            return retained
        times = {}
        for phase in ("cold_ms", "warm_ms"):
            start = perf_counter_ns()
            scan(view.read_node, name, addresses)
            times[phase] = (perf_counter_ns() - start) / 1_000_000
        if mode == "shared_leaf":
            times["shared_cache"] = store._surface_leaf.cache_info()._asdict()
        return times


def ordinary_leaves(path, name):
    with closing(sqlite3.connect(path)) as db:
        part, ref = db.execute("SELECT id,asset_ref FROM octree_parts WHERE part_id=?", (name,)).fetchone()
        rows = db.execute(
            "SELECT r.depth,r.morton,n.state,r.face_ids FROM octree_surface_refs r "
            "JOIN octree_nodes n USING(part,depth,morton) WHERE part=? ORDER BY r.depth,r.morton", (part,)
        ).fetchall()
    assert rows
    addresses = [(d, m) for d, m, _, _ in rows]
    expected = [{"state": state, "surface_refs": json.loads(encoded)} for _, _, state, encoded in rows]
    for mode in MODES:
        with closing(BranchStore(path)) as store, reader_mode(store, mode):
            read = store.indexed_asset(ref, RLock(), part_ids=[name], include_surface=True).read_node
            for address, node in zip(addresses, expected, strict=True):
                assert read(name, *address) == node, (mode, name, address)

    samples = {mode: {"timings": [], "retained_bytes": []} for mode in MODES}
    for i in range(7):
        for mode in (MODES if i % 2 == 0 else reversed(MODES)):
            values = samples[mode]
            values["timings"].append(leaf_trial(path, ref, name, addresses, mode, False))
            if i < 3:
                values["retained_bytes"].append(leaf_trial(path, ref, name, addresses, mode, True))
    for mode, values in samples.items():
        values["median"] = {phase: median(v[phase] for v in values["timings"]) for phase in ("cold_ms", "warm_ms")}
        values["median"]["retained_bytes"] = median(values["retained_bytes"])
    return {"count": len(rows), "unique_leaf_values": len({(r[2], r[3]) for r in rows}), "samples": samples}


def archived_calls(path, task):
    calls = json.loads((ROOT / "result" / task / "calls.json").read_bytes())
    calls = [c for c in calls if c["tool"] in TOOLS and c.get("status") == "ok"]
    oracle = {}
    results = {}
    for mode in MODES:
        samples = []
        with closing(Session.from_record(None, db_path=path)) as session, reader_mode(session._store, mode):
            for call in calls:
                start = perf_counter_ns()
                reply = session.invoke(call["tool"], call["args"])
                ms = (perf_counter_ns() - start) / 1_000_000
                assert reply["status"] == "ok", reply
                encoded = json.dumps(reply["result"], sort_keys=True, separators=(",", ":"), allow_nan=False)
                digest = hashlib.sha256(encoded.encode()).hexdigest()
                call_id = call["id"]
                if mode == "per_address":
                    oracle[call_id] = digest
                else:
                    assert digest == oracle[call_id], (task, call_id)
                samples.append({"id": call_id, "tool": call["tool"], "ms": ms, "result_sha256": digest})
            cache = session._store._surface_leaf.cache_info()._asdict() if mode == "shared_leaf" else None
        results[mode] = {"calls": samples, "shared_cache": cache}
    return results


def main():
    results = {"python": sys.version, "platform": platform.platform(), "tasks": {}}
    with TemporaryDirectory() as tmp:
        for task, parts in (("task07", ("A002", "A001")), ("task09", ("surface",))):
            archive = ROOT / "result" / task / "project.angrid"
            path = Path(tmp) / (task + ".angrid")
            with closing(sqlite3.connect(archive.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as src:
                with closing(sqlite3.connect(path)) as dst:
                    src.backup(dst)
            with archive.open("rb") as file:
                digest = hashlib.file_digest(file, "sha256").hexdigest()
            record = {"archive_sha256": digest, "parts": {}}
            for part in parts:
                result = ordinary_leaves(path, part)
                record["parts"][part] = result
                print(task, part, {k: v["median"] for k, v in result["samples"].items()}, flush=True)
            record["public_replay"] = archived_calls(path, task)
            results["tasks"][task] = record
    (HERE / "leaf_results.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
