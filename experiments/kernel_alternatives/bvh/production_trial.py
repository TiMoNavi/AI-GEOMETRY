"""Measure the indexed-surface tool on archived assets through Session.invoke."""

from contextlib import ExitStack, closing, nullcontext
from hashlib import sha256
import json
from pathlib import Path
import platform
from shutil import copyfile
import sqlite3
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

import numpy as np
from trimesh.triangles import closest_point

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))
from angrid.application.session import Session
from angrid.geometry.assets.adaptive import IndexedAsset


ARCHIVE = ROOT / "result/task07/project.angrid"
TOOL = "geometry-measure-cell-clearance"
GAP = 1 / 512


def invoke(session, name, args):
    receipt = session.invoke(name, args, expected_revision=session.revision)
    assert receipt["status"] == "ok", receipt.get("error", receipt)
    return receipt["result"]


def archive_copy(archive, seed):
    with closing(sqlite3.connect(archive.as_uri() + "?mode=ro&immutable=1", uri=True)) as source:
        with closing(sqlite3.connect(seed)) as copy:
            source.backup(copy)


def fixture(seed):
    archive_copy(ARCHIVE, seed)
    with closing(Session.from_record(None, db_path=seed)) as session:
        cube, sphere = (next(e for e in session.world["entities"] if e["id"] == name)
                        for name in ("A-cube", "A-sphere"))
        assert all("rotation_axes" not in e and "parent_id" not in e for e in (cube, sphere))
        cube_world = session._store.indexed_surface_faces(cube["geometry_ref"], "A002") + cube["translation_m"]
        sphere_local = session._store.indexed_surface_faces(sphere["geometry_ref"], "A001")
        cmin, cmax = cube_world.min(axis=(0, 1)), cube_world.max(axis=(0, 1))
        smin, smax = sphere_local.min(axis=(0, 1)), sphere_local.max(axis=(0, 1))
        shift = (cmin + cmax - smin - smax) / 2
        shift[0] = cmax[0] + GAP - smin[0]
        far = shift + [64., 0., 0.]
        for name, location in (("near-sphere", shift), ("far-sphere", far)):
            invoke(session, "instantiate_geometry_asset", dict(base_version=session.world["version"],
                   asset_ref=sphere["geometry_ref"], entity_id=name, translation_m=location.tolist()))
        return {"A-cube": cube_world, "near-sphere": sphere_local + shift,
                "far-sphere": sphere_local + far, "A-sphere": sphere_local + sphere["translation_m"]}


def plane_gap(support, other):
    """Prove the separating-axis bound is attained by a vertex projecting onto a source triangle."""
    axes = (0, 1)
    low, high = support.min(axis=axes), support.max(axis=axes)
    other_low, other_high = other.min(axis=axes), other.max(axis=axes)
    gaps = np.array([other_low - high, low - other_high])
    direction, axis = np.unravel_index(gaps.argmax(), gaps.shape)
    gap = float(gaps[direction, axis])
    assert gap > 0
    plane, extreme = (high[axis], other_low[axis]) if direction == 0 else (low[axis], other_high[axis])
    side = support[(support[:, :, axis] == plane).all(axis=1)]
    for vertex in np.unique(other[other[:, :, axis] == extreme], axis=0):
        projected = vertex.copy()
        projected[axis] = plane
        p = closest_point(side, np.repeat(projected[None, :], len(side), axis=0))
        if np.linalg.norm(p - projected, axis=1).min() < 1e-12:
            return gap
    raise AssertionError("could not establish the known distance on this fixture")


def check(result, known, threshold, first, second, names=("A002", "A001")):
    assert result["geometry_basis"] == "indexed_triangle_surfaces"
    assert result["geometry_reads"]["source_blob_reads"] == result["source_mesh_decodes"] == 0
    lo, hi = result["distance_interval_m"]
    assert lo <= known + 1e-12 and (hi is None or hi >= known - 1e-12)
    if threshold is None:
        if result["distance_exact"]:
            assert hi - lo < 1e-12 and result["evidence"]
        else:
            assert result["remaining_pairs"] and result["continuation_ref"]
    else:
        assert result["meets_threshold"] is (known >= threshold)
        if known < threshold:
            assert hi < threshold and result["evidence"]
        else:
            assert lo >= threshold
    witness = result["evidence"]
    if witness is not None:
        assert (witness["part_a_id"], witness["part_b_id"]) == names
        p, q = np.asarray(witness["points_m"])
        for mesh, face, point in ((first, witness["face_a"], p), (second, witness["face_b"], q)):
            assert 0 <= face < len(mesh)
            nearest = closest_point(mesh[[face]], point[None, :])[0]
            assert np.linalg.norm(nearest - point) < 1e-12
        assert abs(np.linalg.norm(p - q) - hi) < 1e-12


def timed_query(session, mode, args):
    control = patch.object(IndexedAsset, "read_surface_bvh", lambda *args: None) if mode == "octree" else nullcontext()
    with control:
        started = perf_counter()
        measured = invoke(session, TOOL, args)
        return measured, (perf_counter() - started) * 1000


def run():
    with TemporaryDirectory() as tmp, ExitStack() as opened:
        folder = Path(tmp)
        seed = folder / "scene.angrid"
        meshes = fixture(seed)
        modes = ("octree", "bvh")
        sessions = {}
        open_ms = {}
        cases = []
        for mode in modes:
            path = folder / f"{mode}.angrid"
            copyfile(seed, path)
            start = perf_counter()
            sessions[mode] = opened.enter_context(closing(Session.from_record(None, db_path=path)))
            open_ms[mode] = (perf_counter() - start) * 1000
        for label, entity, threshold in (("far_root_prepass", "far-sphere", 1.),
                                        ("prove_lower_bound", "near-sphere", GAP / 2),
                                        ("find_witness", "near-sphere", 1.5 * GAP),
                                        ("original_pose_first_page", "A-sphere", None)):
            args = dict(moving={"entity_id": "A-cube", "part_id": "A002"}, fixed={"entity_id": entity,
                        "part_id": "A001"}, metric="indexed_surface", max_nodes=65536, max_pairs=65536)
            if threshold is not None:
                args["threshold_m"] = threshold
            else:
                args.update(max_nodes=4096, max_pairs=4096)
            known = plane_gap(meshes["A-cube"], meshes[entity])
            samples = {mode: [] for mode in modes}
            for repeat in range(6):
                for mode in modes if repeat % 2 == 0 else reversed(modes):
                    result, elapsed = timed_query(sessions[mode], mode, args)
                    check(result, known, threshold, meshes["A-cube"], meshes[entity])
                    reads = result["geometry_reads"]
                    samples[mode].append({
                        "ms": elapsed, "face_reads": reads["indexed_surface_face_reads"],
                        "octree_node_lookups": reads["indexed_node_lookups"],
                        "bvh_builds": reads["surface_bvh_builds"], "bvh_hits": reads["surface_bvh_cache_hits"],
                        "source_blob_reads": reads["source_blob_reads"], "stop_reason": result["stop_reason"],
                        "visited_pairs": result["visited_pairs"], "triangle_pairs": result["triangle_pairs_tested"],
                        "interval_m": result["distance_interval_m"], "distance_exact": result["distance_exact"],
                        "meets_threshold": result["meets_threshold"],
                        "evidence": result["evidence"],
                    })
            print(label, {mode: round(median(s["ms"] for s in samples[mode][1:]), 2) for mode in modes}, flush=True)
            cases.append({"case": label, "arguments": args, "independent_distance_m": known,
                          "warm_median_ms": {m: median(s["ms"] for s in samples[m][1:]) for m in modes},
                          "samples": samples})
        return {"python": sys.version, "platform": platform.platform(), "tool": TOOL, "open_ms": open_ms,
                "archive_sha256": sha256(ARCHIVE.read_bytes()).hexdigest(), "cases": cases}


if __name__ == "__main__":
    (HERE / "production_results.json").write_text(json.dumps(run(), indent=2) + "\n", encoding="utf-8")
