"""Convert archived part-local trees; exhaustively compare their finest cells."""

import argparse
from collections import Counter
from contextlib import closing
from fractions import Fraction
from functools import lru_cache
from hashlib import file_digest
import json
from pathlib import Path
import sqlite3
import sys
from threading import RLock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))

from angrid.geometry.assets.voxel_assets import resolve_octree_address
from angrid.persistence.store import BranchStore
from experiments.cube_kernel.layout import PackedTree
from experiments.cube_kernel.query import clearance_at_least


def production_probe(header, asset, part, reader, point):
    """Map a world-axis point in this part-local frame to the containing cell."""
    depth = header["max_depth"]
    width = Fraction(header["root_size_m"]) / (1 << depth)
    axes = [(Fraction(value) - Fraction(origin)) // width
            for value, origin in zip(point, header["origin_m"], strict=True)]
    assert all(0 <= index < (1 << depth) for index in axes)
    morton = sum(((index >> bit) & 1) << (3 * bit + axis)
                 for axis, index in enumerate(axes) for bit in range(depth))
    node = resolve_octree_address(asset, part, header, reader, depth, morton)["node"]
    return {"depth": node["depth"], "morton": node["morton"], "state": node["state"]}


def study_part(store, asset, part, header):
    reader = store.indexed_asset(asset, RLock(), part_ids=[part], include_surface=True)

    @lru_cache(maxsize=None)
    def lookup(address):
        return reader.read_node(part, *address)

    packed = PackedTree.from_logical_tree(header, lambda d, m: lookup((d, m)),
                                          asset_ref=asset, part_id=part)
    depth = header["max_depth"]
    states = Counter()
    different_depths = with_faces = face_mentions = 0
    for code in range(8 ** depth):
        actual = packed.resolve(depth, code)
        source = resolve_octree_address(asset, part, header, lookup, depth, code)["node"]
        state = packed.state(actual)
        refs = tuple(source.get("surface_refs", ()))
        assert state == source["state"], (part, code, state, source)
        assert tuple(packed.face_ids(actual)) == refs, (part, code, refs)
        assert actual.morton == code >> (3 * (depth - actual.depth))
        if actual.depth != source["depth"]:
            different_depths += 1
        states[state] += 1
        with_faces += bool(refs)
        face_mentions += len(refs)
    # In the two closed solids a common interior point can prove overlap.
    sample = (1, 1, 1)
    witness = production_probe(header, asset, part, lookup, sample) if part in ("A001", "A002") else None
    facts = {"asset": asset, "part": part, "header": header, "packed": packed.stats(),
             "finest_addresses_checked": 8 ** depth, "state_counts": dict(states),
             "with_source_faces": with_faces, "source_face_mentions": face_mentions,
             "changed_resolved_depth": different_depths, "state_or_face_ref_mismatches": 0,
             "production_probe_at_1_1_1_m": witness}
    return packed, facts


def trial():
    geometries = {}
    report = {"part_local_coordinates": True,
              "comparison_scope": "Every finest Morton cell; material label and complete ordered source-face IDs.",
              "byte_scope": "Packed topology and face-posting arrays only; excludes source triangles, "
                            "metadata, builder, query frontier, Python object overhead and SQLite.",
              "query_scope": "Part roots are kept in part-local axes and explicitly translated into one frame. "
                             "The transforms are synthetic fixtures, not the archived instance poses.",
              "archives": {}, "parts": {}}
    for task in ("task07", "task09"):
        archive = ROOT / "result" / task / "project.angrid"
        with archive.open("rb") as stream:
            report["archives"][task] = {"path": archive.relative_to(ROOT).as_posix(),
                                        "sha256": file_digest(stream, "sha256").hexdigest()}
        with closing(sqlite3.connect(archive.as_uri() + "?mode=ro&immutable=1", uri=True)) as source:
            with closing(BranchStore()) as store:
                source.backup(store.db)
                rows = list(store.db.execute("SELECT asset_ref,part_id,tree FROM octree_parts ORDER BY id"))
                for asset, part, raw in rows:
                    geometries[part], report["parts"][part] = study_part(store, asset, part, json.loads(raw))
                    print(task, part, report["parts"][part]["state_counts"], flush=True)

    cube, sphere, open_part = (geometries[name] for name in ("A002", "A001", "surface"))
    # Use part-local origins with two explicit synthetic translations:
    # these are registered geometry fixtures, not recovered world-instance poses.
    solid_probes = [report["parts"][name]["production_probe_at_1_1_1_m"] for name in ("A001", "A002")]
    assert all(p["state"] == "solid" for p in solid_probes)
    cube_header = report["parts"]["A002"]["header"]
    ball_header = report["parts"]["A001"]["header"]
    far_axis_gap = (Fraction(5) + Fraction(ball_header["origin_m"][0])
                    - Fraction(cube_header["origin_m"][0]) - Fraction(cube_header["root_size_m"]))
    assert far_axis_gap > 1
    no_solids = report["parts"]["surface"]["state_counts"].get("solid", 0) == 0
    assert no_solids
    cases = [
        ("separated_cube_sphere", cube, sphere, (5, 0, 0), "1", 4096, "certified",
         {"axis": "X", "root_box_gap_lower_m_exact": str(far_axis_gap)}),
        ("overlapping_cube_sphere", cube, sphere, (0, 0, 0), "1", 4096, "excluded",
         {"world_point_m": [1, 1, 1], "production_solid_cells": solid_probes}),
        ("open_surface_against_itself_budgeted", open_part, open_part, (0, 0, 0), "0.001", 32,
         "unresolved", {"has_solid_leaf": False, "unresolved_is_not_a_truth_label": True}),
    ]
    report["queries"] = {}
    for label, a, b, shift, threshold, budget, expected, oracle in cases:
        result = clearance_at_least(a, b, threshold, translation_b=shift, max_visits=budget)
        assert result["status"] == expected, (label, result)
        report["queries"][label] = {"threshold_m": threshold, "translation_b_m": shift, "budget": budget,
                                    "production_check": oracle, "result": result}
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=HERE / "results.json")
    args = parser.parse_args()
    data = trial()
    args.output.write_text(json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
                           encoding="utf8")
    print(args.output)
