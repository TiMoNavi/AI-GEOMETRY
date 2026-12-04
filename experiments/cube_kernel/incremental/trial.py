"""Full rebuild vs incremental edits to closed-cell surface evidence."""

import argparse
from collections import Counter
from dataclasses import asdict
from fractions import Fraction
from hashlib import sha256
from itertools import product
import json
from math import ceil
from pathlib import Path
import platform
from statistics import median
import sys
from time import perf_counter_ns

import trimesh

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))

from angrid.geometry.assets.source_mesh import GLTF_Y_UP_TO_Z_UP
from experiments.cube_kernel.incremental.update import Grid, Snapshot


def translated(tri, delta):
    return tuple(tuple(v + dv for v, dv in zip(vertex, delta)) for vertex in tri)


def fixture():
    h = Fraction(1, 2)
    source = {}
    for i, (x, y, z) in enumerate(product((1, 5, 9, 13), repeat=3)):
        source[i] = ((x+h/2, y+h/2, z+h/2), (x+h, y+h/2, z+h/2), (x+h/2, y+h, z+h/2))
    # Preserve a second independent occupant of the original face's first cell.
    source[64] = translated(source[0], (0, 0, h/4))
    return source, [
        ("cross_brick", {0: translated(source[0], (4, 0, 0))}),
        ("only_face_id", {0: None, 1000: source[0]}),
        ("only_surface_extent", {0: translated(source[0], (0, 0, -h/4))}),
        ("add_remove_batch", {1: None, 3: None, 2000: translated(source[0], (0, 8, 4))}),
        ("wide_move", {i: translated(t, (1, 1, 0)) for i, t in source.items()}),
    ]


def real_fixture():
    path = next((ROOT / "result/task09").rglob("scene09.glb"))
    scene = trimesh.load_scene(path, process=False)
    assert len(scene.graph.nodes_geometry) == 1
    node = scene.graph.nodes_geometry[0]
    transform, key = scene.graph[node]
    mesh = scene.geometry[key].copy()
    mesh.apply_transform(GLTF_Y_UP_TO_Z_UP @ transform)
    assert len(mesh.faces) == 924
    source = {i: tuple(map(tuple, triangle)) for i, triangle in enumerate(mesh.triangles.tolist())}
    single = {0: translated(source[0], (2, 0, 0))}
    broad = {i: translated(t, (Fraction(1,8), 0, 0)) for i, t in source.items()}
    return source, [("cross_brick", single), ("wide_move", broad)], {
        "path": path.relative_to(ROOT).as_posix(), "sha256": sha256(path.read_bytes()).hexdigest(),
        "face_count": len(source), "node": node, "bounds_m": mesh.bounds.tolist(),
        "coordinates": "archived node transform then glTF Y-up to engineering Z-up, in metres"}


def logical(snapshot, grid):
    n = 1 << grid.depth
    leaves = tuple(snapshot.leaf(xyz) for xyz in product(range(n), repeat=3))
    summaries = tuple(snapshot.summary(depth, code) for depth in range(grid.depth - grid.brick_bits + 1)
                      for code in range(8 ** depth))
    cuts = tuple(snapshot.query_plane(axis, Fraction(grid.origin[axis]) + Fraction(grid.size)*q/n)
                 for axis in range(3) for q in (0, Fraction(1, 2), Fraction(5,4), 2, n//2, n-1, n))
    return leaves, summaries, cuts


def sha_logical(data):
    leaves, summaries, cuts = data
    rows = [[x.state, x.face_ids, x.codes.hex()] for x in leaves]
    values = [rows, [asdict(s) for s in summaries], [sorted(q) for q in cuts]]
    return sha256(json.dumps(values, separators=(",", ":")).encode()).hexdigest()


def samples(raw):
    return {"p50_ms": float(median(raw)), "p95_ms": sorted(raw)[ceil(.95 * len(raw))-1], "ms": raw}


def measure(name, grid, original, changes, base, before, rounds):
    expected = dict(original)
    for idx, value in changes.items():
        if value is None:
            del expected[idx]
        else:
            expected[idx] = value
    updated, patch = base.edit(changes)
    rebuilt, rebuild = Snapshot.build(grid, expected)
    after = logical(updated, grid)
    assert after == logical(rebuilt, grid), name
    assert dict(updated.triangles) == dict(rebuilt.triangles), name
    assert logical(base, grid) == before, name
    diffs = Counter()
    for a,b in zip(before[0], after[0]):
        diffs["state"] += a.state != b.state
        diffs["ids"] += a.face_ids != b.face_ids
        diffs["extent"] += a.codes != b.codes
    if name in ("only_face_id", "only_surface_extent"):
        assert diffs["state"] == 0
        assert (diffs["ids"] > 0) == (name == "only_face_id")
        assert (diffs["extent"] > 0) == (name == "only_surface_extent")
    if name == "cross_brick" and len(original) == 65:
        assert updated.leaf((1,1,1)).face_ids == (64,)
        assert updated.leaf((5,1,1)).face_ids == (0,16)
    dirty_bricks = sum(base.bricks.get(k) != updated.bricks.get(k) for k in base.bricks.keys() | updated.bricks.keys())
    shared_bricks = sum(base.bricks[k] is updated.bricks[k] for k in base.bricks.keys() & updated.bricks.keys())
    timings = {"rebuild": [], "edit": []}
    for repetition in range(rounds):
        for mode in (("rebuild", "edit") if repetition % 2 == 0 else ("edit", "rebuild")):
            start = perf_counter_ns()
            value = Snapshot.build(grid, expected) if mode == "rebuild" else base.edit(changes)
            elapsed = (perf_counter_ns() - start)/1e6
            timings[mode].append(elapsed)
            del value
    assert sha_logical(logical(base, grid)) == sha_logical(before)
    return {"changed_source_records": len(changes), "before_face_count": len(original), "after_face_count": len(expected),
            "actual_logical_change": dict(diffs), "changes_in_plane_candidate_sets": sum(a!=b for a,b in zip(before[2], after[2])),
            "unchanged_old_snapshot_verified": True, "source_triangles_equal": True, "new_logical_sha256": sha_logical(after),
            "compared": {"leaf_payloads": len(after[0]), "ancestor_and_brick_summaries": len(after[1]), "plane_candidate_sets": len(after[2])},
            "nonidentical_brick_values":dirty_bricks, "before_allocated_bricks":len(base.bricks),
            "after_allocated_bricks":len(updated.bricks), "shared_brick_objects":shared_bricks,
            "full_work":asdict(rebuild), "incremental_work":asdict(patch),
            "timings":{k:samples(v) for k,v in timings.items()}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=7)
    parser.add_argument("--output", type=Path, default=HERE / "results.json")
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("positive number of repetitions required")
    fixture_source, fixture_changes = fixture()
    real_source, real_changes, real_info = real_fixture()
    report = {"python":sys.version, "platform":platform.platform(), "trimesh": trimesh.__version__, "rounds": args.rounds,
              "interval":"in-process wall time; preassembled target face map for full build; input parsing, exhaustive checks and reporting excluded. One untimed comparison warms both paths; alternate run order; p95 nearest rank.",
              "scope":"fixed root and open-surface evidence; no solid-interior classification, SQLite I/O, persistence or model inference measured",
              "true_input":real_info, "scenes":{}}
    for label, grid, faces, cases in [
            ("controlled", Grid(origin=(0,0,0),size=16,depth=4,brick_bits=2), fixture_source, fixture_changes),
            ("open09", Grid(origin=(-10,-2,-1),size=8,depth=4,brick_bits=2), real_source, real_changes)]:
        base,_ = Snapshot.build(grid, faces)
        before = logical(base, grid)
        result = {"grid":{"origin_m":list(map(float, grid.origin)),"size_m":float(grid.size),"depth":grid.depth,
                             "brick_bits":grid.brick_bits}, "old_logical_sha256":sha_logical(before), "cases":{}}
        for name, changes in cases:
            result["cases"][name] = measure(name,grid,faces,changes,base,before,args.rounds)
            t = result["cases"][name]["timings"]
            print(label,name,round(t["rebuild"]["p50_ms"],3),round(t["edit"]["p50_ms"],3),flush=True)
        report["scenes"][label] = result
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
