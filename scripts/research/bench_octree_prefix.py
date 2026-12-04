"""Measure physical rows and logical node reads under Morton prefix (depth=1, code=0)."""

import argparse
from collections import Counter
from contextlib import closing
from hashlib import file_digest
import json
from pathlib import Path
import sqlite3
import sys
from threading import RLock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from angrid.core.geometry_reads import current_geometry_reads, geometry_read_scope
from angrid.persistence.store import BranchStore


POINT = "SELECT state, child_mask FROM octree_nodes WHERE part=? AND depth=? AND morton=?"
RANGE = """SELECT morton, state, child_mask FROM octree_nodes
           WHERE part=? AND depth=? AND morton>=? AND morton<? ORDER BY morton"""
COUNTERS = ("indexed_node_lookups", "indexed_node_db_reads", "planar_block_node_reads",
            "boundary_block_node_reads", "planar_block_directory_db_reads",
            "planar_block_profile_db_reads", "boundary_block_page_reads")


def walk(asset, part_name):
    visited = Counter()
    pending = [(1, 0)]
    with geometry_read_scope():
        while pending:
            depth, morton = pending.pop()
            node = asset.read_node(part_name, depth, morton)
            if node is None:
                continue
            visited[depth] += 1
            mask = node.get("child_mask", 0)
            pending.extend((depth + 1, morton * 8 + octant) for octant in range(8)
                           if mask & (1 << octant))
        counters = current_geometry_reads.get()
        return {"addressed_nodes_by_depth": dict(sorted(visited.items())),
                **{key: getattr(counters, key) for key in COUNTERS}}


def benchmark(source, archive):
    with archive.open("rb") as stream:
        digest = file_digest(stream, "sha256").hexdigest()
    print("archive:", archive, "sha256:", digest, "sqlite:", sqlite3.sqlite_version)
    for sql, params in ((POINT, (1, 1, 0)), (RANGE, (1, 5, 0, 4096))):
        plans = source.execute("EXPLAIN QUERY PLAN " + sql, params)
        print(" ".join(sql.split()), "=>", [row[3] for row in plans])

    for key, ref, name, tree in source.execute("SELECT id,asset_ref,part_id,tree FROM octree_parts ORDER BY id"):
        depth_limit = json.loads(tree)["max_depth"]
        if depth_limit < 1:
            continue
        physical = {}
        for depth in range(1, depth_limit + 1):
            stop = 8 ** (depth - 1)
            physical[depth] = sum(1 for _ in source.execute(RANGE, (key, depth, 0, stop)))
        print(name, ref, "physical_rows_by_depth", physical)
        with closing(BranchStore()) as store:
            # Isolate lazy index writes and start each part with fresh application caches.
            source.backup(store.db)
            asset = store.indexed_asset(ref, RLock(), part_ids=[name])
            for label in ("cold", "repeat"):
                print(name, label, json.dumps(walk(asset, name)))
            if depth_limit >= 5:
                for code in (0, 1000, 4400):
                    raw = source.execute(POINT, (key, 5, code)).fetchone()
                    resolved = store.read_octree_node(ref, name, 5, code)["node"]
                    print(name, (5, code), "row", raw, "resolved",
                          (resolved["depth"], resolved["morton"], resolved["state"], resolved["stored"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", nargs="?", type=Path, default=ROOT / "result/task07/project.angrid",
                        help="closed, exported .angrid archive")
    archive = parser.parse_args().archive.resolve(strict=True)
    with closing(sqlite3.connect(archive.as_uri() + "?mode=ro&immutable=1", uri=True)) as source:
        benchmark(source, archive)
