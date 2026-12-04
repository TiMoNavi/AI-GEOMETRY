"""Check each production spatial backend against archived geometry and independent references."""

import argparse
from collections import Counter
from contextlib import closing
from fractions import Fraction
from hashlib import file_digest
from itertools import product
import json
from pathlib import Path
from random import Random
import shutil
import sys
from tempfile import TemporaryDirectory

import numpy as np
import trimesh

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from angrid.geometry.backends import PartQueries
from angrid.geometry.queries.cell_selection import walk_selection
from angrid.persistence.store import BranchStore


def grid_leaf(tree, rows, cell):
    depth, code = 0, 0
    while True:
        row = rows.get((depth, code))
        if row is None or "state" in row:
            return (depth, code, row is not None, row["state"] if row else tree["default_leaf_state"],
                    tuple(row.get("surface_refs", ())) if row else ())
        depth += 1
        bits = [(x >> (tree["max_depth"] - depth)) & 1 for x in cell]
        code = code * 8 + bits[0] + 2 * bits[1] + 4 * bits[2]


def reference_intervals(tree, rows, start, end):
    # Enumerate every finest-grid plane crossing and classify interval midpoints.
    n = 1 << tree["max_depth"]
    pitch = Fraction(tree["root_size_m"]) / n
    a = [(Fraction(x) - Fraction(y)) / pitch for x, y in zip(start, tree["origin_m"])]
    v = [(Fraction(y) - Fraction(x)) / pitch for x, y in zip(start, end)]
    ticks = {Fraction(0), Fraction(1)}
    for x, dx in zip(a, v):
        if dx:
            ticks.update(t for i in range(n + 1) if 0 < (t := (i - x) / dx) < 1)
    ticks = sorted(ticks)
    intervals = []
    for t, u in zip(ticks, ticks[1:]):
        cell = [int((x + (t + u) * dx / 2) // 1) for x, dx in zip(a, v)]
        if not any(v) or not all(0 <= x < n for x in cell):
            continue
        leaf = grid_leaf(tree, rows, cell)
        if intervals and intervals[-1][2] == leaf:
            intervals[-1] = (intervals[-1][0], u, leaf)
        else:
            intervals.append((t, u, leaf))
    return intervals


def voxel_checks(part):
    tree = part.tree
    rows = {(r["depth"], r["morton"]): {k: v for k, v in r.items() if k not in ("depth", "morton")}
            for r in tree["nodes"]}
    addresses = 0
    for depth in range(tree["max_depth"] + 1):
        for code in range(8**depth):
            assert part.dag.read(depth, code) == rows.get((depth, code))
            addresses += 1
    for budget in (1, 27, 512):
        params = {"regions": [{"depth": 1, "morton": 0}], "max_nodes": budget, "stop_depth": 4}
        baseline = walk_selection(tree, lambda d, m: rows.get((d, m)), **params)
        assert part.run({"op": "select-dag", **params}) == baseline
        for brick_size in (0, 4, 8):
            assert part.run({"op": "select-brick", "brick_size": brick_size, **params}) == baseline

    n = 1 << tree["max_depth"]
    rng = Random(4721)
    indices = [[rng.randrange(n) for _ in range(3)] for _ in range(504)]
    indices.extend(map(list, product((0, n-1), repeat=3)))
    vdb = part.run({"op": "material-vdb", "coordinates": indices})
    assert vdb["states"] == [grid_leaf(tree, rows, p)[3] for p in indices]

    rays = [([-.5, .5, .5], [1.5, .5, .5]), ([1, 1, 1], [0, 0, 0]),
            ([0, 0, 0], [1, 1, 1]), ([-1, 1, 0], [1, 1, 0]), ([-1, 1, 0], [0, 0, 0])]
    for _ in range(24):
        rays.append(([rng.randrange(-4, 12) / 8 for _ in range(3)], [rng.randrange(0, 8) / 8 for _ in range(3)]))
    states = Counter()
    for a, b in rays:
        start, end = ([lo + x * tree["root_size_m"] for lo, x in zip(tree["origin_m"], p)] for p in (a, b))
        intervals = reference_intervals(tree, rows, start, end)
        traced = part.run({"op": "trace-segment", "start": start, "end": end})
        actual = traced["intervals"]
        assert [(Fraction(r["t_enter"]), Fraction(r["t_exit"]),
                 (r["depth"], r["morton"], r["stored"], r["state"], tuple(r.get("surface_refs", ()))))
                for r in actual] == intervals
        assert traced["first_solid"] == next((x for x in actual if x["state"] == "solid"), None)
        assert traced["first_possible"] == next((x for x in actual if x["state"] != "empty"), None)
        states.update(r["state"] for r in actual)
    return {"dag": part.run({"op": "dag-stats"}), "verified_addresses": addresses, "selection_budgets": [1, 27, 512],
            "compact_selection_sizes": [0, 4, 8],
            "segments": len(rays), "interval_counts_by_state": dict(states), "vdb_samples": len(indices),
            "vdb": {k: v for k, v in vdb.items() if k != "states"}}


def surface_checks(part):
    source = np.asarray(part.triangles)
    lo, hi = np.min(source, axis=(0, 1)), np.max(source, axis=(0, 1))
    assert len(np.unique(source.reshape(-1, 3), axis=0)) == 8 and len(source) == 12
    for tri in source:
        assert any(np.all(tri[:, i] == plane) for i in range(3) for plane in (lo[i], hi[i]))
    mid = (lo + hi) / 2
    half = (hi - lo) / 2
    points = [mid, lo, hi, mid + [half[0] + .25, 0, 0], mid + [half[0] + .125, 0, 0], mid + 2 * half]
    points += list(np.random.default_rng(129).uniform(lo - half, hi + half, size=(96, 3)))
    query = part.run({"op": "signed-distance", "points": np.asarray(points).tolist(), "threshold_m": .125, "resolution": 6})
    truth = []
    for p, row in zip(points, query["results"], strict=True):
        delta = abs(p - mid) - half
        d = np.linalg.norm(np.maximum(delta, 0)) + min(delta.max(), 0)
        truth.append(d)
        assert row["interval_m"][0] - 1e-12 <= d <= row["interval_m"][1] + 1e-12
        assert bool(d >= .125) == row["meets_threshold"]
    assert query["exact_fallbacks"] > 0 and query["corner_decisions"] > 0
    ranked = part.run({"op": "rank-points", "points": np.asarray(points).tolist(), "threshold_m": .125,
                       "limit": 8, "resolution": 6})
    selected = ranked["selected_indices"]
    assert len(set(selected)) == len(selected) == 8
    assert [row["index"] for row in ranked["certified"]] == selected
    for row in ranked["certified"]:
        d = truth[row["index"]]
        assert bool(d >= .125) == row["meets_threshold"]
        assert row["interval_m"][0] - 1e-12 <= d <= row["interval_m"][1] + 1e-12
    top = sorted(range(len(points)), key=truth.__getitem__, reverse=True)[:len(selected)]
    surface = part.run({"op": "dual-contour", "resolution": 6})
    mesh = trimesh.Trimesh(surface["vertices_m"], surface["faces"], process=False)
    assert mesh.is_watertight and mesh.is_winding_consistent and mesh.volume > 0
    assert np.allclose(mesh.bounds, [lo, hi], atol=1e-10, rtol=0)
    assert abs(mesh.volume - np.prod(hi - lo)) < 1e-9
    for hit in surface["source_edge_hits"]:
        triangles = source[hit["face_ids"]]
        p = hit["point_m"]
        closest = trimesh.triangles.closest_point(triangles, np.tile(p, (len(triangles), 1)))
        assert np.max(np.linalg.norm(closest - p, axis=1)) < 1e-9
    return {"signed_queries": len(points), "exact_fallbacks": query["exact_fallbacks"],
            "corner_decisions": query["corner_decisions"], "bounds_m": mesh.bounds.tolist(), "volume_m3": mesh.volume,
            "rank_candidates": len(points), "rank_selected": selected, "rank_certified_count": len(selected),
            "analytic_top_k_overlap": len(set(top).intersection(selected)), "analytic_top_k": top,
            "watertight": mesh.is_watertight, "winding_consistent": mesh.is_winding_consistent,
            "vertices": len(mesh.vertices), "triangles": len(mesh.faces), "hermite_hits": len(surface["source_edge_hits"])}

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results-root", type=Path, default=ROOT / "result")
    parser.add_argument("--output", type=Path, default=Path(__file__).with_name("spatial_backends_trial.json"))
    args = parser.parse_args()
    result = {}
    with TemporaryDirectory() as directory:
        for task, names in (("task07", ("A002", "A001")), ("task09", ("surface",))):
            source = args.results_root / task / "project.angrid"
            with source.open("rb") as data:
                digest = file_digest(data, "sha256").hexdigest()
            copy = Path(directory) / (task + ".angrid")
            shutil.copyfile(source, copy)
            with closing(BranchStore(copy)) as store:
                for name in names:
                    refs = store.db.execute("SELECT asset_ref FROM octree_parts WHERE part_id=?", (name,)).fetchall()
                    assert len(refs) == 1, "fixture must identify exactly one asset for this part"
                    ref, = refs[0]
                    part = PartQueries.from_store(store, ref, name)
                    detail = voxel_checks(part)
                    if name == "A002":
                        detail["cube_surface"] = surface_checks(part)
                    if name == "surface":
                        for op in ("signed-distance", "dual-contour"):
                            params = {"points": [[0, 0, 0]], "threshold_m": 0} if op == "signed-distance" else {}
                            try:
                                part.run({"op": op, "resolution": 3, **params})
                            except ValueError as error:
                                assert "closed solid" in str(error)
                                detail[f"{op}_rejection"] = str(error)
                            else:
                                raise AssertionError("open source accepted for signed volume")
                    result[f"{task}/{name}"] = dict(detail, archive_sha256=digest, asset_ref=ref)
            with source.open("rb") as data:
                assert file_digest(data, "sha256").hexdigest() == digest
    args.output.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
