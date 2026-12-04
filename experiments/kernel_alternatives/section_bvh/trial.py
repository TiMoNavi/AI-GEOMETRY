"""Time indexed section calls with an axis-plane broad phase on the existing source BVH."""

import argparse
from contextlib import ExitStack, closing
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from angrid.application.session import Session
from angrid.core.rotation import IDENTITY, is_lattice_rotation, rotate_vector
from angrid.geometry.assets.adaptive import IndexedAsset
from angrid.geometry.queries import plane_candidates


HERE = Path(__file__).resolve().parent
TOOL = "geometry-measure-section"
OLD = plane_candidates.plane_face_candidates
SEMANTIC = ("metric", "geometry_basis", "unit", "coordinate_space", "plane_point_m", "plane_normal",
            "tolerance_m", "closed_mesh", "intersected_face_ids", "segments", "contours", "touch_points_m",
            "coplanar_face_ids", "section_area_m2", "area_status", "complete_for_section", "stop_reason",
            "asset_ref", "entity_id", "part_id", "branch", "step", "world_version", "surface_policy",
            "source_completeness_basis", "source_triangle_count")


def bvh_candidates(asset, part, plane_point_m, plane_normal, **options):
    axes = options.get("rotation_axes", IDENTITY)
    world_axis = next((i for i, x in enumerate(plane_normal) if x), None)
    if (sum(bool(x) for x in plane_normal) != 1 or not is_lattice_rotation(axes)
            or part.get("prismatic_profile") or options.get("record_cut_cells")
            or (part.get("surface_evidence") or {}).get("candidate_coverage") != "conservative"
            or part.get("indexed_surface_face_count") != part["triangle_count"]):
        return OLD(asset, part, plane_point_m, plane_normal, **options)
    bvh = asset.read_surface_bvh(part["part_id"])
    if bvh is None:
        return OLD(asset, part, plane_point_m, plane_normal, **options)
    signed_axis = axes[world_axis]
    axis = abs(signed_axis) - 1
    origin = rotate_vector(axes, part["octree"]["origin_m"])[world_axis]
    shift = options["translation_m"][world_axis]
    offset = float(Fraction(origin) + Fraction(shift) - Fraction(plane_point_m[world_axis]))
    tolerance = options["tolerance_m"]
    ids, stack = [], [0]
    nodes = 0
    while stack:
        node_id = stack.pop()
        nodes += 1
        start = node_id * 6 + axis
        lo, hi = bvh._bounds[start], bvh._bounds[start + 3]
        if signed_axis < 0:
            lo, hi = -hi, -lo
        # The section kernel uses these same two rounded operations. Both are monotone.
        if (lo - origin) + offset > tolerance or (hi - origin) + offset < -tolerance:
            continue
        left, right = bvh._links[2*node_id:2*node_id+2]
        if left < 0:
            first = ~left
            ids.extend(bvh._faces[first:first + right])
        else:
            stack.extend((left, right))
    return sorted(ids), {"search_method": "source_bvh_axis", "bvh_node_tests": nodes, "visited_nodes": 0,
                         "section_coverage_basis": "source_bvh_axis_slab"}


def all_faces(asset, part, *args, **kwargs):
    return list(range(part["triangle_count"])), {"search_method": "exhaustive", "visited_nodes": 0}


def session_for(archive, path):
    with closing(sqlite3.connect(archive.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as source:
        with closing(sqlite3.connect(path)) as target:
            source.backup(target)
    return closing(Session.from_record(None, db_path=path))


def run_one(session, args, mode):
    count = args.get("triangle_budget", 100_000)

    def eligible(asset, part, *coordinates, **options):
        if count < part["triangle_count"]:
            return OLD(asset, part, *coordinates, **options)
        return bvh_candidates(asset, part, *coordinates, **options)

    with ExitStack() as changes:
        if mode in ("octree", "bvh"):
            changes.enter_context(patch.object(IndexedAsset, "read_section_bvh", return_value=None))
        if mode in ("bvh", "all"):
            provider = eligible if mode == "bvh" else all_faces
            changes.enter_context(patch.object(plane_candidates, "plane_face_candidates", provider))
        start = perf_counter()
        reply = session.invoke(TOOL, args)
        elapsed = (perf_counter() - start) * 1000
    assert reply["status"] == "ok", reply
    r = reply["result"]
    digest = sha256(json.dumps([r[k] for k in SEMANTIC], separators=(",", ":"),
                               allow_nan=False).encode("utf-8")).hexdigest()
    return digest, {"ms": elapsed, "method": r["search_method"], "visited_octree": r["visited_nodes"],
                    "bvh_nodes": r.get("bvh_node_tests", 0), "candidates": r["candidate_triangle_count"],
                    "hits": len(r["intersected_face_ids"]), "segments": len(r["segments"]),
                    "contours": len(r["contours"]), "stop_reason": r["stop_reason"],
                    "area": r["section_area_m2"], "source_complete": r["source_complete"],
                    "face_reads": r["geometry_reads"]["indexed_surface_face_reads"],
                    "source_blob_reads": r["geometry_reads"]["source_blob_reads"],
                    "bvh_builds": r["geometry_reads"].get("surface_bvh_builds", 0),
                    "bvh_hits": r["geometry_reads"].get("surface_bvh_cache_hits", 0)}


def run_group(task, items, repeats, tmp, *, production=False, warm_clearance=False):
    archive = ROOT / "result" / task / "project.angrid"
    modes = ["octree", "default" if production else "bvh"]
    records = {label: {"arguments": args, "samples": {mode: [] for mode in modes}} for label, args in items}
    expected = {}
    with session_for(archive, tmp / "oracle.angrid") as oracle:
        for label, args in items:
            mode = "octree" if "triangle_budget" in args else "all"
            expected[label], stats = run_one(oracle, args, mode)
            records[label].update(oracle=mode, proof_sha256=expected[label], oracle_faces=stats["candidates"])
    with ExitStack() as stack:
        sessions = {mode: stack.enter_context(session_for(archive, tmp / f"{mode}.angrid")) for mode in modes}
        prep = {}
        if warm_clearance:
            for mode, session in sessions.items():
                start = perf_counter()
                response = session.invoke("geometry-measure-cell-clearance",
                    {"moving": {"entity_id": "A-cube", "part_id": "A002"},
                     "fixed": {"entity_id": "A-sphere", "part_id": "A001"},
                     "metric": "indexed_surface", "branch": "main", "step": 2})
                assert response["status"] == "ok", response
                result = response["result"]
                prep[mode] = {"ms": (perf_counter()-start) * 1000, "interval_m": result["distance_interval_m"],
                              "builds": result["geometry_reads"]["surface_bvh_builds"]}
                assert result["distance_exact"] and prep[mode]["builds"] == 2
        for i in range(repeats):
            for mode in modes if i % 2 == 0 else reversed(modes):
                for label, args in items:
                    digest, stats = run_one(sessions[mode], args, mode)
                    assert digest == expected[label], (task, label, mode, stats)
                    assert stats["source_blob_reads"] == 0
                    records[label]["samples"][mode].append(stats)
    summary = {}
    for mode in modes:
        totals = [sum(data["samples"][mode][i]["ms"] for data in records.values()) for i in range(repeats)]
        summary[mode] = {"first_sequence_ms": totals[0], "warm_sequence_median_ms": median(totals[1:])}
    return {"asset_file_sha256": sha256(archive.read_bytes()).hexdigest(), "totals": summary,
            "prewarm_clearance": prep, "cases": records}


def archived(task):
    calls = json.loads((ROOT / "result" / task / "calls.json").read_bytes())
    return [(str(c["id"]), c["args"]) for c in calls if c["tool"] == TOOL and c.get("status") == "ok"]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--production-default", action="store_true")
    production = parser.parse_args().production_default
    task09 = archived("task09")
    base = dict(task09)["5841"]
    small = {**base, "triangle_budget": 7}
    controls = [("budget_7", small), ("oblique", {**base, "plane_normal": [1, .2, -.3]}),
                ("far", {**base, "plane_point_m": [100, 0, 0]})]
    groups = {"09_sequence": ("task09", task09), "07_sphere": ("task07", archived("task07")[:1]),
              "04_coplanar": ("task04", archived("task04")[:1]),
              "03_profile": ("task03", archived("task03")[:1]), "controls": ("task09", controls)}
    if production:
        groups["07_after_clearance"] = groups["07_sphere"]
    with TemporaryDirectory() as tmp:
        results = {}
        for name, (task, items) in groups.items():
            directory = Path(tmp) / name
            directory.mkdir()
            result = run_group(task, items, 5, directory, production=production,
                               warm_clearance=name == "07_after_clearance")
            results[name] = result
            print(name, len(items), results[name]["totals"], flush=True)
    if production:
        def cold_sequence(name):
            return [case["samples"]["default"][0] for case in results[name]["cases"].values()]
        sequence = cold_sequence("09_sequence")
        assert sequence[0]["method"] == "octree" and sum(x["bvh_builds"] for x in sequence) == 1
        assert all(s["method"] == "octree" for s in results["07_sphere"]["cases"]["5411"]["samples"]["default"])
        assert all(s["method"] == "source_bvh_axis" and s["bvh_builds"] == 0
                   for s in results["07_after_clearance"]["cases"]["5411"]["samples"]["default"])
    output = "production_results.json" if production else "results.json"
    (HERE / output).write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
