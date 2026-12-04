"""Compare indexed point reads with block-aware, layer-local Morton range reads."""

import argparse
from bisect import bisect_right
from collections import Counter, OrderedDict
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from itertools import groupby
import json
from math import ceil
from pathlib import Path
import platform
import random
import shutil
import sqlite3
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from threading import RLock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))

from angrid.geometry.assets.voxel_assets import MAX_OCTREE_DEPTH, resolve_octree_address
from angrid.persistence.store import BranchStore


class PointReader:
    def __init__(self, store, ref, part, part_key, tree):
        self.store = store
        self.ref = ref
        self.part = part
        self.key = part_key
        self.tree = tree
        self.lock = RLock()
        self.asset = store.indexed_asset(ref, self.lock, part_ids=[part], include_surface=True)

    def batch(self, addresses):
        def lookup(addr):
            return self.asset.read_node(self.part, *addr)
        return [resolve_octree_address(self.ref, self.part, self.tree, lookup, *addr) for addr in addresses]


class RangeReader(PointReader):
    """Prototype for immutable archived assets; one bounded node cache per reader."""

    def __init__(self, *args):
        super().__init__(*args)
        self.cache = OrderedDict()

    def load(self, level, codes):
        fresh = []
        found = {}
        starts, blocks, cut, reserved = self.store._block_ranges(self.key)
        for code in codes:
            address = level, code
            if address in self.cache:
                self.cache.move_to_end(address)
                found[code] = self.cache[address]
                continue
            position = bisect_right(starts, code << (3 * (MAX_OCTREE_DEPTH - level))) - 1
            if position >= 0:
                _, depth, prefix, boundary = blocks[position]
                if level >= depth and code >> (3 * (level - depth)) == prefix:
                    # The root of a boundary page remains an ordinary node row.
                    if not boundary or level > depth:
                        found[code] = self.asset.read_node(self.part, level, code)
                        continue
            if 0 <= cut < level and (code >> (3 * (level - cut))) not in reserved:
                found[code] = self.asset.read_node(self.part, level, code)
                continue
            fresh.append(code)
        # Consecutive keys only. A long interval spanning unrelated gaps would
        # move the cost of scattered queries into hidden SQL over-read.
        for _, group in groupby(enumerate(sorted(fresh)), key=lambda item: item[1] - item[0]):
            run = [code for _, code in group]
            found.update(dict.fromkeys(run))
            rows = self.store.db.execute(
                """SELECT n.morton,n.state,n.child_mask,r.face_ids FROM octree_nodes n
                   LEFT JOIN octree_surface_refs r USING(part,depth,morton)
                   WHERE n.part=? AND n.depth=? AND n.morton>=? AND n.morton<? ORDER BY n.morton""",
                (self.key, level, run[0], run[-1] + 1))
            for code, state, mask, refs in rows:
                node = {"state": state} if state is not None else {"child_mask": mask}
                if refs is not None:
                    node["surface_refs"] = json.loads(refs)
                found[code] = node
        for code, node in found.items():
            self.cache[level, code] = node
        while len(self.cache) > 32768:
            self.cache.popitem(last=False)
        return found

    def batch(self, addresses):
        # Collect ancestors and one child level, required by the public result
        # when a requested address names a branch. Stop descending at coarse leaves.
        wanted = [set() for _ in range(self.tree["max_depth"] + 1)]
        for depth, code in addresses:
            for level in range(depth + 1):
                wanted[level].add(code >> (3 * (depth - level)))
            if depth < self.tree["max_depth"]:
                wanted[depth + 1].update(range(code * 8, code * 8 + 8))
        nodes = {}
        with self.lock, self.store._index_lock:
            parents = {}
            for depth, codes in enumerate(wanted):
                if depth:
                    codes = [c for c in codes if "child_mask" in (parents.get(c >> 3) or {})]
                if not codes:
                    break
                parents = self.load(depth, codes)
                nodes.update(((depth, code), node) for code, node in parents.items())
        return [resolve_octree_address(self.ref, self.part, self.tree, nodes.__getitem__, *addr) for addr in addresses]


def workloads(depth):
    rng = random.Random(731)
    extent = 8 ** depth
    local = [(depth, n) for n in range(min(extent, 512))]
    scatter = [(depth, n) for n in rng.sample(range(extent), min(512, extent))]
    boundaries = [(d, n) for d in range(depth + 1)
                  for n in rng.sample(range(8 ** d), min(512, 8 ** d))]
    targeted = [(5, n) for n in (0, 1000, 4400)] if depth >= 5 else []
    return {"prefix512": local, "scatter512": scatter}, boundaries + targeted


def time_query(reader, addresses):
    start = perf_counter_ns()
    result = reader.batch(addresses)
    return (perf_counter_ns() - start) / 1e6, result


def stats(values):
    return {"p50_ms": round(median(values), 3), "p95_ms": round(sorted(values)[ceil(.95 * len(values)) - 1], 3),
            "samples_ms": [round(v, 3) for v in values]}


def measure(store, factory, addresses, repetitions):
    readers = {"point": PointReader, "range": RangeReader}
    samples = {label: {"fresh": [], "repeat": []} for label in readers}
    sql = {}
    for i in range(repetitions):
        order = list(readers) if i % 2 == 0 else list(reversed(readers))
        for label in order:
            store._clear_geometry_cache()
            reader = factory(readers[label])
            for mode in ("fresh", "repeat"):
                elapsed, observed = time_query(reader, addresses)
                samples[label][mode].append(elapsed)
                if i == 0 and label == "point" and mode == "fresh":
                    expected = observed
                assert observed == expected, (label, mode, i)
    # Count SQL separately so tracing does not change latency samples.
    for label, ctor in readers.items():
        store._clear_geometry_cache()
        reader = factory(ctor)
        sql[label] = {}
        for mode in ("fresh", "repeat"):
            stmts = []
            store.db.set_trace_callback(stmts.append)
            try:
                assert reader.batch(addresses) == expected
            finally:
                store.db.set_trace_callback(None)
            sql[label][mode] = len(stmts)
    return {"addresses": len(addresses), "sql_statements": sql,
            "latency": {k: {m: stats(v) for m, v in times.items()} for k, times in samples.items()}}


@contextmanager
def memory_archive(path):
    # A raw backup of a v1 archive would remove the tables created by BranchStore.
    with TemporaryDirectory() as tmp, closing(BranchStore()) as store:
        copy = Path(tmp) / "archive.sqlite3"
        shutil.copyfile(path, copy)
        with closing(BranchStore(copy)) as source:
            source.db.backup(store.db)
        yield store


def run(repetitions):
    report = {"utc": datetime.now(timezone.utc).isoformat(), "python": platform.python_version(),
              "sqlite": sqlite3.sqlite_version, "platform": platform.platform(),
              "processor": platform.processor(), "repetitions": repetitions, "seed": 731, "archives": {}}
    for task in ("task07", "task09"):
        archive = ROOT / "result" / task / "project.angrid"
        info = {"sha256": sha256(archive.read_bytes()).hexdigest(), "parts": {}}
        report["archives"][task] = info
        with memory_archive(archive) as store:
            for key, ref, part, raw in store.db.execute("SELECT id,asset_ref,part_id,tree FROM octree_parts"):
                tree = json.loads(raw)
                def factory(ctor):
                    return ctor(store, ref, part, key, tree)
                cases, extra = workloads(tree["max_depth"])
                addresses = sorted(set(extra).union(*cases.values()))
                expected = factory(PointReader).batch(addresses)
                observed = factory(RangeReader).batch(addresses)
                for addr, a, b in zip(addresses, expected, observed, strict=True):
                    assert a == b, (part, addr, a, b)
                assert expected == observed
                nodes = [r["node"] for r in expected]
                counts = Counter(n["state"] for n in nodes)
                coarse = sum(n["depth"] < addr[0] for n, addr in zip(nodes, addresses))
                info["parts"][part] = {
                    "asset": ref, "max_depth": tree["max_depth"], "default_leaf": tree["default_leaf_state"],
                    "unique_addresses_checked": len(addresses), "states": dict(counts), "coarse_answers": coarse,
                    "answers_with_source_faces": sum(bool(n.get("surface_refs")) for n in nodes),
                    "mismatches": 0, "cases": {name: measure(store, factory, query, repetitions)
                                               for name, query in cases.items()}}
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repetitions", type=int, default=21)
    parser.add_argument("--output", type=Path, default=HERE / "results.json")
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("--repetitions must be positive")
    report = run(args.repetitions)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(args.output)
