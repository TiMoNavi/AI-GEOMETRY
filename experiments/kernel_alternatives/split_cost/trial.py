"""Compare two ways to split the same bounding-volume hierarchy on source clearance."""

import argparse
from contextlib import ExitStack, closing, nullcontext
from functools import partial
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch
import json
import platform
import sys

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "bvh"))
from production_trial import ARCHIVE, GAP, ROOT, TOOL, Session, archive_copy, check, fixture, invoke, plane_gap
from angrid.geometry.assets.surface_bvh import SurfaceBVH


def half_area(low, high):
    dx, dy, dz = (high - low).T
    return dx * dy + dy * dz + dz * dx


class BinnedTree(SurfaceBVH):
    """16 split bins along the longest centroid axis, same packed layout and exact reader."""

    def _build(self, ids, low, high, centers):
        if len(ids) <= 4:
            return super()._build(ids, low, high, centers)
        node = len(self._links) // 2
        self._links.extend((0, 0))
        self._bounds.extend(low[ids].min(axis=0))
        self._bounds.extend(high[ids].max(axis=0))
        points = centers[ids]
        origin = points.min(axis=0)
        extent = points.max(axis=0) - origin
        axis = extent.argmax()
        if extent[axis] == 0:
            left, right = np.array_split(ids, 2)
        else:
            bins = np.minimum(15, ((points[:, axis] - origin[axis]) / extent[axis] * 16).astype(int))
            counts = np.bincount(bins, minlength=16)
            lower = np.full((16, 3), np.inf)
            upper = np.full((16, 3), -np.inf)
            np.minimum.at(lower, bins, low[ids])
            np.maximum.at(upper, bins, high[ids])
            left_area = half_area(np.minimum.accumulate(lower)[:-1], np.maximum.accumulate(upper)[:-1])
            right_area = half_area(np.minimum.accumulate(lower[::-1])[-2::-1],
                                   np.maximum.accumulate(upper[::-1])[-2::-1])
            left_count = counts.cumsum()[:-1]
            split = np.argmin(left_area * left_count + right_area * (len(ids) - left_count))
            left, right = ids[bins <= split], ids[bins > split]
        a = self._build(left, low, high, centers)
        b = self._build(right, low, high, centers)
        self._links[2 * node] = a
        self._links[2 * node + 1] = b
        return node


MEDIAN = partial(SurfaceBVH, split_strategy="median")


def verify_tree(tree, triangles):
    assert sorted(tree._faces) == list(range(len(triangles)))

    def visit(node):
        box = np.array(tree._bounds[node*6:node*6+6]).reshape(2, 3)
        left, right = tree._links[node*2:node*2+2]
        if left < 0:
            assert 1 <= right <= 4
            faces = triangles[list(tree._faces[~left:~left+right])]
            lo, hi = faces.min(axis=(0, 1)), faces.max(axis=(0, 1))
            depth = 0
        else:
            (alo, ahi, ad), (blo, bhi, bd) = visit(left), visit(right)
            lo, hi, depth = np.minimum(alo, blo), np.maximum(ahi, bhi), 1 + max(ad, bd)
        assert np.array_equal(box[0], lo) and np.array_equal(box[1], hi)
        return lo, hi, depth

    return visit(0)[2]


def build_cost(triangles, builders):
    times = {name: [] for name in builders}
    stats = {}
    for rep in range(3):
        for name in (builders if rep % 2 == 0 else reversed(builders)):
            start = perf_counter()
            tree = builders[name](triangles)
            times[name].append(1000 * (perf_counter() - start))
            if rep == 0:
                stats[name] = dict(bytes=tree.nbytes, nodes=len(tree._links)//2, depth=verify_tree(tree, triangles))
    return {name: {**stats[name], "ms": values, "median_ms": median(values)} for name, values in times.items()}


def elapsed_call(session, builder, args):
    override = nullcontext() if builder is SurfaceBVH else patch("angrid.geometry.assets.surface_bvh.SurfaceBVH", builder)
    with override:
        start = perf_counter()
        result = invoke(session, TOOL, args)
        elapsed = 1000 * (perf_counter() - start)
    return result, elapsed


def run(production_default=False):
    builders = {"median": MEDIAN, **({"auto": SurfaceBVH} if production_default else {"sah16": BinnedTree})}
    cases, builds = [], {}
    with TemporaryDirectory() as temp:
        folder = Path(temp)
        for task, archive in (("02", ROOT / "result/task02/project.angrid"), ("07", ARCHIVE)):
            base = folder / (task + ".angrid")
            if task == "07":
                world_meshes = fixture(base)
            else:
                archive_copy(archive, base)
            with ExitStack() as stack:
                sessions = {}
                for arm in (*builders, "oracle"):
                    path = folder / f"{task}-{arm}.angrid"
                    archive_copy(base, path)
                    sessions[arm] = stack.enter_context(closing(Session.from_record(None, db_path=path)))
                oracle = sessions.pop("oracle")
                if task == "02":
                    log = json.loads((archive.parent / "calls.json").read_bytes())
                    selected = [(str(c["id"]), c["args"]) for c in log if c.get("id") in (5596, 5602, 5604)]
                    assert len(selected) == 3
                else:
                    selected = []
                    for label, entity, threshold in (("original", "A-sphere", None),
                                                     ("near_witness", "near-sphere", 1.5*GAP),
                                                     ("near_proof", "near-sphere", GAP/2)):
                        args = dict(moving={"entity_id": "A-cube", "part_id": "A002"},
                                    fixed={"entity_id": entity, "part_id": "A001"}, metric="indexed_surface")
                        if threshold is not None:
                            args["threshold_m"] = threshold
                        selected.append((label, args))
                for label, args in selected:
                    world = oracle._store.snapshot(args["branch"], args["step"])[0] if task == "02" else oracle.world
                    meshes, parts = [], []
                    for side in ("moving", "fixed"):
                        part = args[side]["part_id"]
                        entity = next(e for e in world["entities"] if e["id"] == args[side]["entity_id"])
                        assert "rotation_axes" not in entity and "parent_id" not in entity
                        local = oracle._store.indexed_surface_faces(entity["geometry_ref"], part)
                        meshes.append(local + entity["translation_m"])
                        if task == "07":
                            assert np.array_equal(meshes[-1], world_meshes[entity["id"]])
                        parts.append(part)
                        key = f"{task}/{part}"
                        if key not in builds:
                            builds[key] = {"faces": len(local), "arms": build_cost(local, builders)}
                    distance = plane_gap(*meshes[::-1]) if task == "02" else plane_gap(*meshes)
                    parts = tuple(parts)
                    threshold = args.get("threshold_m")
                    samples = {arm: [] for arm in builders}
                    for rep in range(6):
                        for arm in (builders if rep % 2 == 0 else reversed(builders)):
                            result, elapsed = elapsed_call(sessions[arm], builders[arm], args)
                            check(result, distance, threshold, *meshes, names=parts)
                            if threshold is None:
                                assert result["distance_exact"]
                            assert not result.get("prior_face_pair_retested")
                            samples[arm].append({"ms": elapsed, "nodes": result["visited_pairs"],
                                "triangles": result["triangle_pairs_tested"], "stop": result["stop_reason"],
                                "builds": result["geometry_reads"]["surface_bvh_builds"],
                                "interval": result["distance_interval_m"], "witness": result["evidence"]})
                    budgets = {}
                    if label == "5602":
                        for arm in builders:
                            first, _ = elapsed_call(sessions[arm], builders[arm], {**args, "max_nodes": 1, "max_pairs": 1})
                            assert first["visited_pairs"] <= 1 and first["triangle_pairs_tested"] <= 1
                            check(first, distance, None, *meshes, names=parts)
                            final, _ = elapsed_call(sessions[arm], builders[arm], {"continuation_ref": first["continuation_ref"]})
                            check(final, distance, None, *meshes, names=parts)
                            assert final["distance_exact"]
                            budgets[arm] = [first["stop_reason"], final["stop_reason"]]
                    warm = {arm: median(s["ms"] for s in values[1:]) for arm, values in samples.items()}
                    print(task, label, warm, flush=True)
                    cases.append({"task": task, "case": label, "args": args, "expected_m": distance,
                                  "warm_ms": warm, "samples": samples, "single_node_then_resume": budgets})
    return {"python": sys.version, "numpy": np.__version__, "platform": platform.platform(),
            "builds": builds, "cases": cases}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--production-default", action="store_true")
    production = parser.parse_args().production_default
    output = "production_results.json" if production else "results.json"
    (HERE / output).write_text(json.dumps(run(production), indent=2) + "\n", encoding="utf-8")
