"""Replay unsigned point-threshold sequences on immutable archive copies."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import platform
import sqlite3
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from unittest.mock import patch

import numpy as np
from trimesh.triangles import closest_point

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))
from angrid.application.handlers import entity_queries
from angrid.application.session import Session
from angrid.persistence.store import BranchStore


MODES = ("disabled", "production")
REPEATS = 7
KERNEL = entity_queries.query_point_to_part
TOOL = "query_point_to_part"


def cases():
    cube = [.1875, .734375, .8125]
    shell = [.8, .7, .4]
    return {
        "cube_exact_seed": [("seed", cube, None),
            *[(f"neighbor_{i}", [cube[0], cube[1] + i / 512, cube[2]], .125) for i in range(1, 7)],
            ("inclusive_equal", [.1875, .8, .83], .1875),
            ("near_surface_false", [.0625, .8, .83], .125),
            ("outside_root", [-2, -2, -2], .25)],
        "cube_lower_bound_seed": [("seed", cube, .125),
            *[(f"neighbor_{i}", [cube[0], cube[1], cube[2] + i / 1024], .09) for i in range(1, 5)]],
        "open_exact_seed": [("seed", shell, None),
            *[(f"neighbor_{i}", [shell[0] + i / 1024, shell[1], shell[2]], .2) for i in range(1, 7)],
            ("threshold_too_high", shell, .3)],
    }


def distance_oracle(triangles, local, cube):
    point = np.array(local)
    witnesses = closest_point(triangles, np.broadcast_to(point, (len(triangles), 3)))
    distance = float(np.linalg.norm(witnesses - point, axis=1).min())
    if cube:
        outside = np.maximum(np.maximum(0, -point), point - 2.5)
        analytic = (float(np.linalg.norm(outside)) if outside.any()
                    else float(np.minimum(point, 2.5 - point).min()))
        assert abs(analytic - distance) <= 1e-12
        return analytic
    return distance


def prepare(path, task, cases):
    cube = task == "task07"
    part = "A002" if cube else "surface"
    with closing(BranchStore(path)) as store:
        (body,) = store.db.execute("SELECT body FROM steps WHERE branch='main' AND n=1").fetchone()
        entity = json.loads(body)["changes"][0]["after"]
        triangles = store.indexed_surface_faces(entity["geometry_ref"], part)
    prepared = []
    for label, local, threshold in cases:
        shift = entity["translation_m"]
        world = [x + offset for x, offset in zip(local, shift)]
        # Use the effective local coordinates of the submitted world floats.
        actual = [x - offset for x, offset in zip(world, shift)]
        distance = distance_oracle(triangles, actual, cube)
        args = dict(entity_id=entity["id"], part_id=part, point_m=world, branch="main", step=1)
        if threshold is not None:
            args["threshold_m"] = threshold
        prepared.append((label, args, distance))
    return prepared


def decode(reply, distance, threshold):
    assert reply["status"] == "ok", reply
    r = reply["result"]
    lo, hi = r["distance_interval_m"]
    assert lo <= distance + 1e-12 and (hi is None or distance <= hi + 1e-12)
    if threshold is None:
        assert r["distance_exact"] and abs(r["unsigned_distance_m"] - distance) <= 1e-12
    else:
        assert r["meets_threshold"] is (distance >= threshold)
    proof = r.get("threshold_basis") == "prior_point_lipschitz"
    if proof:
        assert r["visited_nodes"] == r["triangles_tested"] == 0
        assert not r["source_mesh_decoded"] and r["nearest_face_id"] is None
        assert "witness_face_id" not in r and r["meets_threshold"] is True
    return {k: r[k] for k in (
        "distance_interval_m", "distance_exact", "meets_threshold", "point_classification", "nearest_face_id",
        "nearest_point_world_m", "witness_face_id", "witness_point_world_m", "threshold_basis",
        "prior_point_m", "prior_distance_lower_interval_m", "visited_nodes", "triangles_tested",
        "source_mesh_decoded", "stop_reason") if k in r}


def run(path, prepared):
    samples = {m: [] for m in MODES}
    records = {}
    def independent(*args, **kwargs):
        return KERNEL(*args, **{**kwargs, "_prior_point_bound": None, "_save_point_bound": None})

    for repetition in range(REPEATS):
        for mode in (MODES if repetition % 2 == 0 else reversed(MODES)):
            times = []
            kernel = independent if mode == "disabled" else KERNEL
            with closing(Session.from_record(None, db_path=path)) as session, patch.object(
                    entity_queries, "query_point_to_part", kernel):
                for label, args, distance in prepared:
                    start = perf_counter_ns()
                    reply = session.invoke(TOOL, args)
                    times.append((perf_counter_ns() - start) / 1e6)
                    observation = decode(reply, distance, args.get("threshold_m"))
                    record = records.setdefault(label, {"args": args, "oracle_m": distance})
                    assert record.setdefault(mode, observation) == observation
                    if mode == "production":
                        assert record["disabled"]["meets_threshold"] == observation["meets_threshold"]
                        if observation.get("threshold_basis") != "prior_point_lipschitz":
                            assert observation == record["disabled"], (label, observation, record)
            samples[mode].append(times)
    summary = {}
    for mode in MODES:
        rows = samples[mode]
        summary[mode] = {"sequence_ms": median(map(sum, rows)), "seed_ms": median(r[0] for r in rows),
                         "following_ms": median(sum(r[1:]) for r in rows),
                         "total_visited": sum(r[mode]["visited_nodes"] for r in records.values()),
                         "total_triangles": sum(r[mode]["triangles_tested"] for r in records.values())}
    for label, record in records.items():
        if label.startswith("neighbor"):
            assert record["production"].get("threshold_basis") == "prior_point_lipschitz", label
    return {"ms_by_call": samples, "summary": summary, "records": records}


def main():
    history = {p.parent.name: [c["id"] for c in json.loads(p.read_bytes())
                               if c["tool"].replace("-", "_") == TOOL]
               for p in sorted((ROOT / "result").glob("task*/calls.json"))}
    data = {"python": sys.version, "platform": platform.platform(), "archive_calls": history,
            "repeats": REPEATS, "fingerprints": {}, "series": {}}
    with TemporaryDirectory() as tmp:
        for task in ("task07", "task09"):
            archive = ROOT / "result" / task / "project.angrid"
            path = Path(tmp) / f"{task}.angrid"
            with closing(sqlite3.connect(archive.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as src:
                with closing(sqlite3.connect(path)) as dst:
                    src.backup(dst)
            with archive.open("rb") as f:
                digest = sha256()
                for block in iter(lambda: f.read(1024 * 1024), b""):
                    digest.update(block)
            data["fingerprints"][task] = digest.hexdigest()
            for name, series in cases().items():
                if name.startswith("cube") == (task == "task07"):
                    result = run(path, prepare(path, task, series))
                    data["series"][name] = result
                    print(name, result["summary"], flush=True)
    (HERE / "results.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
