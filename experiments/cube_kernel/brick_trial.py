"""Compare packed adaptive topology with fixed Morton-addressed material bricks."""

from collections import Counter
from contextlib import closing
from functools import lru_cache
import json
from pathlib import Path
import sqlite3
from struct import Struct
import sys
from threading import RLock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))

from angrid.geometry.assets.voxel_assets import resolve_octree_address
from angrid.persistence.store import BranchStore
from experiments.cube_kernel.layout import PackedTree


STATES = ("empty", "solid", "boundary", "unknown")
ENTRY = Struct("<I")


def encode(states, width):
    volume = width ** 3
    directory = bytearray()
    mixed_payload = bytearray()
    uniform_counts = Counter()
    for start in range(0, len(states), volume):
        block = states[start:start + volume]
        assert len(block) == volume
        if block.count(block[0]) == volume:
            directory.extend(ENTRY.pack(block[0]))
            uniform_counts[STATES[block[0]]] += 1
            continue
        mixed_index = len(mixed_payload) // (volume // 4)
        directory.extend(ENTRY.pack(len(STATES) + mixed_index))
        for i in range(0, volume, 4):
            octet = sum(block[i + j] << (j * 2) for j in range(4))
            mixed_payload.append(octet)
    return bytes(directory), bytes(mixed_payload), dict(uniform_counts)


def decode(directory, payload, width, morton):
    volume = width ** 3
    block, local = divmod(morton, volume)
    tag = ENTRY.unpack_from(directory, block * ENTRY.size)[0]
    if tag < len(STATES):
        return tag
    mixed = tag - len(STATES)
    octet = payload[mixed * (volume // 4) + local // 4]
    return (octet >> ((local % 4) * 2)) & 3


def compare(store, asset, part, header):
    source = store.indexed_asset(asset, RLock(), part_ids=[part], include_surface=True)

    @lru_cache(maxsize=None)
    def lookup(addr):
        return source.read_node(part, *addr)

    depth = header["max_depth"]
    states = bytes(STATES.index(resolve_octree_address(asset, part, header, lookup, depth, m)["node"]["state"])
                   for m in range(8 ** depth))
    packed = PackedTree.from_logical_tree(header, lambda d, m: lookup((d, m)), asset_ref=asset, part_id=part)
    result = {"asset": asset, "root_depth": depth, "finest_cells": len(states),
              "dense_2bit_bytes": (len(states) + 3) // 4,
              "adaptive_topology_with_pruning_summaries_bytes": packed.stats()["packed_topology_bytes"]}
    for width in (4, 8):
        directory, mixed, counts = encode(states, width)
        for code, expected in enumerate(states):
            assert decode(directory, mixed, width, code) == expected, (part, width, code)
        result[str(width)] = {"directory_bytes": len(directory), "directory_entries": len(directory) // ENTRY.size,
                              "uniform_blocks_by_state": counts, "mixed_blocks": len(mixed) // (width**3 // 4),
                              "mixed_material_bytes": len(mixed), "total_bytes": len(directory) + len(mixed),
                              "verified_cell_labels": len(states)}
    return result


def trial():
    result = {"scope": "One fixed-width uint32 little-endian directory entry per Morton brick. Tags 0..3 "
                       "denote empty, solid, boundary, unknown; other entries index packed mixed bricks. "
                       "Mixed bricks carry 2 bits per finest cell. Counts are actual buffer lengths. "
                       "Excludes source faces, geometry header, object overhead and any multi-level bounds. "
                       "Adaptive topology includes child masks and internal material summaries useful for pruning.",
              "parts": {}}
    for task in ("task07", "task09"):
        path = ROOT / "result" / task / "project.angrid"
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as source:
            with closing(BranchStore()) as store:
                source.backup(store.db)
                for asset, part, header in store.db.execute("SELECT asset_ref,part_id,tree FROM octree_parts"):
                    result["parts"][part] = compare(store, asset, part, json.loads(header))
    return result


if __name__ == "__main__":
    report = trial()
    (HERE / "brick_results.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
    for part, stats in report["parts"].items():
        print(part, "4x4x4:", stats["4"]["total_bytes"], "8x8x8:", stats["8"]["total_bytes"],
              "packed tree:", stats["adaptive_topology_with_pruning_summaries_bytes"])
