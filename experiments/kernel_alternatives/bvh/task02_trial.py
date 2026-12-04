"""Replay unmodified first-page calls from the archived chair-wall measurements."""

from contextlib import ExitStack, closing
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

from production_trial import HERE, ROOT, TOOL, Session, archive_copy, check, plane_gap, timed_query


def run():
    folder = ROOT / "result/task02"
    archive = folder / "project.angrid"
    log = folder / "calls.json"
    calls = [c for c in json.loads(log.read_bytes()) if c["tool"] == TOOL
             and c["args"].get("metric") == "indexed_surface" and c["args"].get("step") == 3
             and c["result"].get("stop_reason") == "triangle_budget_reached"]
    modes = ("octree", "bvh")
    cases = []
    with TemporaryDirectory() as tmp, ExitStack() as opened:
        sessions = {}
        for mode in (*modes, "oracle"):
            path = Path(tmp) / f"{mode}.angrid"
            archive_copy(archive, path)
            sessions[mode] = opened.enter_context(closing(Session.from_record(None, db_path=path)))
        oracle = sessions["oracle"]
        for c in calls:
            args = c["args"]
            world = oracle._store.snapshot(args["branch"], args["step"])[0]
            names = tuple(args[key]["part_id"] for key in ("moving", "fixed"))
            meshes = []
            for key, name in zip(("moving", "fixed"), names):
                entity = next(e for e in world["entities"] if e["id"] == args[key]["entity_id"])
                assert "rotation_axes" not in entity and "parent_id" not in entity
                mesh = oracle._store.indexed_surface_faces(entity["geometry_ref"], name)
                meshes.append(mesh + entity["translation_m"])
            known = plane_gap(meshes[1], meshes[0])
            samples = {m: [] for m in modes}
            for repeat in range(4):
                for mode in modes if repeat % 2 == 0 else reversed(modes):
                    result, elapsed = timed_query(sessions[mode], mode, args)
                    check(result, known, None, *meshes, names=names)
                    reads = result["geometry_reads"]
                    samples[mode].append({
                        "ms": elapsed, "distance_exact": result["distance_exact"],
                        "interval_m": result["distance_interval_m"], "stop_reason": result["stop_reason"],
                        "triangle_pairs": result["triangle_pairs_tested"], "visited_pairs": result["visited_pairs"],
                        "bvh_builds": reads["surface_bvh_builds"], "bvh_hits": reads["surface_bvh_cache_hits"],
                        "face_reads": reads["indexed_surface_face_reads"], "source_blob_reads": reads["source_blob_reads"],
                        "evidence": result["evidence"],
                    })
            warm = {m: median(s["ms"] for s in samples[m][1:]) for m in modes}
            print(c["id"], names, {m: (round(warm[m], 2), samples[m][-1]["distance_exact"]) for m in modes}, flush=True)
            cases.append({"archived_call_id": c["id"], "arguments": args, "distance_m": known,
                          "archived_interval_m": c["result"]["distance_interval_m"],
                          "warm_median_ms": warm, "samples": samples})
    assert len(cases) == 3
    return {"tool": TOOL, "archive_sha256": sha256(archive.read_bytes()).hexdigest(),
            "calls_sha256": sha256(log.read_bytes()).hexdigest(), "cases": cases}


if __name__ == "__main__":
    (HERE / "task02_results.json").write_text(json.dumps(run(), indent=2) + "\n", encoding="utf-8")
