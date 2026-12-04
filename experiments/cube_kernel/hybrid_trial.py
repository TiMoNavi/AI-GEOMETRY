"""Measure adaptive and mixed-layout buffers under equivalent query semantics."""

import argparse
from contextlib import closing
from hashlib import file_digest
import json
from pathlib import Path
import sqlite3
import sys
from threading import RLock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))

from experiments.cube_kernel.hybrid import HybridTree
from experiments.cube_kernel.layout import PackedTree
from experiments.cube_kernel.query import clearance_at_least
from angrid.persistence.store import BranchStore


def measure(packed, hybrid):
    by_depth = []
    with_refs = 0
    for depth in range(packed.max_depth + 1):
        count = 8 ** depth
        for code in range(count):
            expected = packed.resolve(depth, code)
            actual = hybrid.resolve(depth, code)
            assert (expected.depth, expected.morton) == (actual.depth, actual.morton), (depth, code)
            assert packed.state(expected) == hybrid.state(actual), (depth, code)
            assert packed.states(expected) == hybrid.states(actual), (depth, code)
            refs = packed.face_ids(expected)
            assert refs == hybrid.face_ids(actual), (depth, code)
            with_refs += bool(refs)
        by_depth.append(count)
    return {"checked_by_requested_depth": by_depth, "checked_total": sum(by_depth),
            "checked_face_postings": with_refs, "mismatches": 0}


def study():
    layouts = {key: {} for key in ("adaptive", "brick4", "brick8")}
    report = {"scope": "Actual packed buffer lengths for topology, material summaries, mixed blocks, "
                       "source-face list indices and source-face IDs. Python object overhead, query "
                       "frontiers, builder and source mesh coordinates excluded across configurations.",
              "archives": {}, "parts": {}, "queries": {}}
    for task in ("task07", "task09"):
        archive = ROOT / "result" / task / "project.angrid"
        with archive.open("rb") as stream:
            report["archives"][task] = {"sha256": file_digest(stream, "sha256").hexdigest(),
                                        "path": archive.relative_to(ROOT).as_posix()}
        with closing(sqlite3.connect(archive.as_uri() + "?mode=ro&immutable=1", uri=True)) as source:
            with closing(BranchStore()) as store:
                source.backup(store.db)
                for asset_ref, part, raw in store.db.execute("SELECT asset_ref,part_id,tree FROM octree_parts"):
                    asset = store.indexed_asset(asset_ref, RLock(), part_ids=[part], include_surface=True)
                    packed = PackedTree.from_logical_tree(json.loads(raw), lambda d, m: asset.read_node(part, d, m),
                                                          asset_ref=asset_ref, part_id=part)
                    layouts["adaptive"][part] = packed
                    stats = packed.stats()
                    stats["total_buffer_bytes"] = stats["packed_topology_bytes"] + stats["packed_face_bytes"]
                    comparisons = {"adaptive": stats}
                    for bits in (2, 3):
                        name = f"brick{1 << bits}"
                        hybrid = HybridTree.from_packed(packed, brick_bits=bits)
                        layouts[name][part] = hybrid
                        comparisons[name] = {"buffers": hybrid.stats(), "validation": measure(packed, hybrid)}
                    report["parts"][part] = comparisons
                    print(task, part, "verified", flush=True)
    cases = (("separated", "A002", "A001", (5, 0, 0), "1", 4096, "certified"),
             ("overlapping", "A002", "A001", (0, 0, 0), "1", 4096, "excluded"),
             ("open_budgeted", "surface", "surface", (0, 0, 0), "0.001", 32, "unresolved"))
    for case, a, b, shift, threshold, budget, expected in cases:
        outputs = {}
        for name, trees in layouts.items():
            output = clearance_at_least(trees[a], trees[b], threshold, translation_b=shift, max_visits=budget)
            assert output["status"] == expected, (case, name, output)
            outputs[name] = output
        baseline = outputs["adaptive"]
        report["queries"][case] = {"threshold_m": threshold, "translation_b_m": shift,
                                   "budget": budget, "outputs": outputs,
                                   "same_full_receipts": all(r == baseline for r in outputs.values())}
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=HERE / "results-hybrid.json")
    args = parser.parse_args()
    result = study()
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf8")
    print(args.output)
