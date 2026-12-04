"""Actual OpenVDB material grid vs the archived production hierarchy and a dense control."""

import argparse
from collections import Counter
from contextlib import closing
from functools import lru_cache
from hashlib import file_digest
from itertools import product
import json
import math
from pathlib import Path
import platform
import random
import sqlite3
import statistics
import sys
import tempfile
from threading import RLock
from time import perf_counter_ns

import openvdb as vdb

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))
from angrid.persistence.store import BranchStore


LABELS = ("empty", "solid", "boundary", "unknown")


def timed(fn):
    start = perf_counter_ns()
    value = fn()
    return value, (perf_counter_ns() - start) / 1e6


def summary(samples):
    return {"p50_ms": statistics.median(samples),
            "p95_ms": sorted(samples)[math.ceil(.95 * len(samples)) - 1],
            "samples_ms": samples}


def bounds_leaves(reader, depth_limit):
    pending = [(0, 0, (0, 0, 0))]
    while pending:
        depth, morton, lo = pending.pop()
        record = reader(depth, morton)
        width = 1 << (depth_limit - depth)
        if "state" in record:
            yield lo, width, LABELS.index(record["state"])
            continue
        for octant in range(8):
            if record["child_mask"] & (1 << octant):
                offset = tuple(v + ((octant >> i) & 1) * (width // 2) for i, v in enumerate(lo))
                pending.append((depth + 1, 8 * morton + octant, offset))


def material_at(reader, coord, depth_limit, default):
    """State-only projection of AnGrid's resolve_octree_address using the real indexed reader."""
    x, y, z = coord
    morton = 0
    for depth in range(depth_limit + 1):
        node = reader(depth, morton)
        if node is None:
            return default
        if "state" in node:
            return LABELS.index(node["state"])
        shift = depth_limit - depth - 1
        octant = ((x >> shift) & 1) + 2*((y >> shift) & 1) + 4*((z >> shift) & 1)
        if not node["child_mask"] & (1 << octant):
            return default
        morton = 8*morton + octant
    raise AssertionError("unterminated octree")


def make_vdb(leaves, default, header):
    grid = vdb.FloatGrid(float(default))
    grid.name = "material"
    pitch = header["root_size_m"] / (1 << header["max_depth"])
    grid.transform = vdb.createLinearTransform(pitch)
    grid.transform.postTranslate(tuple(o + pitch / 2 for o in header["origin_m"]))
    accessor = grid.getAccessor()
    for lo, width, state in leaves:
        if state == default:
            continue
        if width == 1:
            accessor.setValueOn(lo, float(state))
        else:
            hi = tuple(v + width - 1 for v in lo)
            grid.fill(lo, hi, float(state))
    grid.prune()
    return grid


def make_dense(leaves, default, n):
    dense = bytearray([default]) * (n**3)
    for (x,y,z), width, state in leaves:
        line = bytes([state]) * width
        for i in range(x, x + width):
            for j in range(y, y + width):
                start = (i * n + j) * n + z
                dense[start:start+width] = line
    return dense


def benchmark(store, ref, part, tree, repeats):
    depth = tree["max_depth"]
    n = 1 << depth
    default = LABELS.index(tree["default_leaf_state"])
    asset, handle_ms = timed(lambda: store.indexed_asset(ref, RLock(), part_ids=[part], include_surface=False))
    def read_node(d,m):
        return asset.read_node(part,d,m)
    leaves, decode_ms = timed(lambda: list(bounds_leaves(read_node, depth)))
    prep = {"openvdb": [], "dense": []}
    for r in range(7):
        builders = [("openvdb", lambda: make_vdb(leaves, default, tree)),
                    ("dense", lambda: make_dense(leaves, default, n))]
        for name, builder in (builders if r % 2 == 0 else reversed(builders)):
            output, elapsed = timed(builder)
            prep[name].append(elapsed)
            if name == "openvdb":
                grid = output
            else:
                dense = output
    with tempfile.TemporaryDirectory() as tmp:
        path = str(Path(tmp) / "material.vdb")
        _, write_ms = timed(lambda: vdb.write(path, grid))
        grid, load_ms = timed(lambda: vdb.read(path, "material"))
        file_bytes = Path(path).stat().st_size
    pitch = tree["root_size_m"]/n
    for idx in [(0,0,0), (n-1,n-1,n-1)]:
        assert all(abs(actual-(o+pitch*(i+.5))) < 1e-10 for actual,o,i in
                   zip(grid.transform.indexToWorld(idx), tree["origin_m"], idx))
    scalar = grid.getConstAccessor().getValue
    def production(coords):
        return bytes(material_at(read_node,p,depth,default) for p in coords)
    def vdb_query(coords):
        return bytes(int(scalar(p)) for p in coords)
    def flat(coords):
        return bytes(dense[(x*n + y)*n + z] for x,y,z in coords)
    counts = Counter()
    cached = lru_cache(maxsize=None)(read_node)
    for coord in product(range(n), repeat=3):
        ref_state = material_at(cached, coord, depth, default)
        assert int(scalar(coord)) == dense[(coord[0]*n+coord[1])*n+coord[2]] == ref_state
        counts[LABELS[ref_state]] += 1
    workloads = {}
    rng = random.Random(713 + depth)
    fn = {"production": production, "openvdb": vdb_query, "dense": flat}
    for pattern in ["random", "coherent"]:
        measured = {name: [] for name in fn}
        for i in range(repeats):
            if pattern == "random":
                coords = [tuple(rng.randrange(n) for _ in range(3)) for _ in range(512)]
            else:
                origin = tuple(rng.randrange(n//8)*8 for _ in range(3))
                coords = [tuple(a+b for a,b in zip(origin,p)) for p in product(range(8), repeat=3)]
            names = list(fn)
            outputs = []
            for name in names[i % 3:] + names[:i % 3]:
                value, elapsed = timed(lambda: fn[name](coords))
                outputs.append(value)
                measured[name].append(elapsed)
            assert outputs[0] == outputs[1] == outputs[2]
        workloads[pattern] = {name: summary(times) for name,times in measured.items()}
        prod_ms = workloads[pattern]["production"]["p50_ms"]
        for name in prep:
            delta = prod_ms - workloads[pattern][name]["p50_ms"]
            workloads[pattern][name]["amortize_batches_512"] = (
                math.ceil((decode_ms + statistics.median(prep[name]))/delta) if delta > 0 else None)
    return {"asset": ref, "depth": depth, "finest_cells": n**3, "default": LABELS[default],
            "checked_counts": dict(counts), "vdb_tree_bytes": grid.memUsage(), "dense_bytes": len(dense),
            "vdb_file_bytes": file_bytes, "vdb_active_count": grid.activeVoxelCount(), "vdb_leaves": grid.leafCount(),
            "production_handle_ms": handle_ms, "common_leaf_decode_ms": decode_ms,
            "prep": {k: summary(v) for k,v in prep.items()}, "vdb_write_ms": write_ms, "vdb_reload_ms": load_ms,
            "workloads": workloads}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repeats", type=int, default=30)
    parser.add_argument("--out", type=Path, default=HERE/"results.json")
    args = parser.parse_args()
    if args.repeats < 3:
        parser.error("at least three repetitions required")
    result = {"python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
              "openvdb": vdb.LIBRARY_VERSION, "platform": platform.platform(), "batch_size": 512,
              "repeats": args.repeats, "archives": {}, "parts": {}}
    for task in ["task07", "task09"]:
        path = ROOT / "result" / task / "project.angrid"
        with path.open("rb") as f:
            result["archives"][task] = file_digest(f, "sha256").hexdigest()
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro&immutable=1", uri=True)) as src:
            with closing(BranchStore()) as store:
                src.backup(store.db)
                for ref,part,header in store.db.execute("select asset_ref,part_id,tree from octree_parts order by id"):
                    result["parts"][part] = benchmark(store, ref, part, json.loads(header), args.repeats)
                    print(part, result["parts"][part]["checked_counts"], flush=True)
    args.out.write_text(json.dumps(result, indent=2)+"\n", encoding="utf8")


if __name__ == "__main__":
    main()
