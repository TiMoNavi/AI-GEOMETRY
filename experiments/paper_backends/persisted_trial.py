"""Replay persisted brick pages and full row indexes on restored archive snapshots."""

import argparse
from contextlib import closing, nullcontext, ExitStack
import gc
from hashlib import file_digest, sha256
import json
from pathlib import Path
import platform
import sqlite3
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

from angrid.application.session import Session
from angrid.geometry.assets.boundary_blocks import expand_boundary_blocks
from angrid.geometry.assets.planar_blocks import expand_tree
from angrid.persistence.store import BranchStore
from angrid.persistence.surface_faces import read_faces


def flat_writer(store, part, tree):
    # The two INSERT projections used before persisted bricks (e1e38e2).
    store.db.executemany("INSERT INTO octree_nodes VALUES(?,?,?,?,?)", (
        (part, n["depth"], n["morton"], n.get("state"), n.get("child_mask")) for n in tree["nodes"]))
    store.db.executemany("INSERT INTO octree_surface_refs VALUES(?,?,?,?)", (
        (part, n["depth"], n["morton"], json.dumps(n["surface_refs"], separators=(",", ":")))
        for n in tree["nodes"] if "surface_refs" in n))


def backend(mode):
    if mode == "brick":
        return nullcontext()
    stack = ExitStack()
    stack.enter_context(patch.object(BranchStore, "_write_part_nodes", flat_writer))
    stack.enter_context(patch.object(BranchStore, "_ensure_brick_layouts", lambda *_: None))
    return stack


def archive_copy(source, target):
    uri = source.resolve().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db, closing(sqlite3.connect(target)) as copy:
        db.backup(copy)


def assets(path):
    with closing(sqlite3.connect(path)) as db:
        result = []
        for ref, raw in db.execute("SELECT id,manifest FROM assets ORDER BY id"):
            asset = json.loads(raw)
            triangles = {}
            for part in asset["parts"]:
                part["octree"] = expand_tree(expand_boundary_blocks(part["octree"]))
                key, = db.execute("SELECT id FROM octree_parts WHERE asset_ref=? AND part_id=?",
                                  (ref, part["part_id"])).fetchone()
                triangles[part["part_id"]] = read_faces(db, key, part["triangle_count"], None)
            result.append((asset, triangles))
        return result


def stats(path):
    with closing(sqlite3.connect(path)) as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        counts = {t: db.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in (
            "octree_nodes", "octree_surface_refs", "octree_brick_pages", "octree_brick_layouts",
            "octree_planar_blocks", "octree_boundary_blocks") if t in tables}
        return {"file_bytes": path.stat().st_size, "page_size": db.execute("PRAGMA page_size").fetchone()[0],
                "page_count": db.execute("PRAGMA page_count").fetchone()[0],
                "freelist_count": db.execute("PRAGMA freelist_count").fetchone()[0], "rows": counts}


def compact_size(path, compact):
    archive_copy(path, compact)
    with closing(sqlite3.connect(compact)) as db:
        db.execute("VACUUM")
    return compact.stat().st_size


def rebuild_flat(path, data):
    with closing(BranchStore(path)) as store, store.atomic():
        store.db.execute("DELETE FROM octree_surface_refs")
        store.db.execute("DELETE FROM octree_nodes")
        for asset, _ in data:
            for part in asset["parts"]:
                key, = store.db.execute("SELECT id FROM octree_parts WHERE asset_ref=? AND part_id=?",
                                        (asset["asset_ref"], part["part_id"])).fetchone()
                flat_writer(store, key, part["octree"])


def build_assets(directory, data, repeats):
    result = {m: {"ms": []} for m in ("flat", "brick")}
    for i in range(repeats):
        for mode in (result if i % 2 == 0 else reversed(result)):
            path = directory / f"build-{mode}-{i}.sqlite3"
            with backend(mode), closing(BranchStore(path)) as store:
                start = perf_counter()
                for manifest, triangles in data:
                    assert store.put_asset(manifest["asset_ref"], manifest, surface_faces=triangles)
                result[mode]["ms"].append((perf_counter() - start) * 1000)
            if i == 0:
                result[mode]["storage"] = stats(path)
                result[mode]["vacuum_bytes"] = compact_size(path, directory / f"compact-{mode}.sqlite3")
            path.unlink()
    for record in result.values():
        record["median_ms"] = median(record["ms"])
    return result


def cases(task, history):
    by_id = {c["id"]: c for c in json.loads(history.read_bytes())}
    if task == "task07":
        cases = []
        for identifier in (5352, 5353, 5433):
            c = by_id[identifier]
            # The experimental branch predates the optional scan_scope field.
            args = {k: v for k, v in c["args"].items() if k != "scan_scope"}
            cases.append((str(identifier), c["tool"], args))
        selection = dict(by_id[5353]["args"]["selection"])
        cases.append(("sphere_measure", "geometry-measure-cells", dict(selection=selection, max_nodes=192, step=2)))
        return cases
    target = {"entity_id": "scene09", "part_id": "surface", "regions": [{"depth": 1, "morton": 0}]}
    return [("open_select", "geometry-select-cells", dict(selection=target, depth=6, max_nodes=512, step=1)),
            ("open_measure", "geometry-measure-cells", dict(selection=target, max_nodes=512, step=1))]


def public_call(session, tool, args):
    start = perf_counter()
    reply = session.invoke(tool, args)
    duration = (perf_counter() - start) * 1000
    assert reply["status"] == "ok", (tool, reply)
    result = dict(reply["result"])
    reads = result.pop("geometry_reads")
    semantic = json.dumps(result, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return {"ms": duration, "sha256": sha256(semantic).hexdigest(), "reads": reads}


def replay(paths, workloads, repeats):
    records = {}
    for label, tool, args in workloads:
        sample = {}
        for n in range(repeats):
            for mode in (paths if n % 2 == 0 else reversed(paths)):
                with backend(mode), closing(Session.from_record(None, db_path=paths[mode])) as session:
                    for phase in ("cold", "warm"):
                        gc.collect()
                        result = public_call(session, tool, args)
                        row = sample.setdefault(mode, {}).setdefault(phase, {"ms": [], "reads": result["reads"],
                                                                           "sha256": result["sha256"]})
                        assert result["reads"] == row["reads"]
                        assert result["sha256"] == row["sha256"]
                        row["ms"].append(result["ms"])
        for phase in ("cold", "warm"):
            assert sample["flat"][phase]["sha256"] == sample["brick"][phase]["sha256"], (label, phase)
            physical = {"indexed_node_db_reads", "brick_page_reads", "brick_node_lookups"}
            logical = [{k: v for k, v in arm[phase]["reads"].items() if k not in physical}
                       for arm in sample.values()]
            assert logical[0] == logical[1], (label, phase, "logical reads")
            for arm in sample.values():
                arm[phase]["median_ms"] = median(arm[phase]["ms"])
        records[label] = {"tool": tool, "args": args, "samples": sample}
    return records


def run_archive(folder, directory, repeats):
    source = folder / "project.angrid"
    with source.open("rb") as stream:
        fingerprint = file_digest(stream, "sha256").hexdigest()
    paths = {m: directory / f"{m}.sqlite3" for m in ("flat", "brick")}
    for path in paths.values():
        archive_copy(source, path)
    data = assets(paths["flat"])
    build = build_assets(directory, data, repeats)
    rebuild_flat(paths["flat"], data)
    workload = cases(folder.name, folder / "calls.json")
    before = stats(paths["brick"])
    first_access = {}
    with closing(Session.from_record(None, db_path=paths["brick"])) as session:
        for label, name, args in workload:
            first_access[label] = public_call(session, name, args)
    after = stats(paths["brick"])
    samples = replay(paths, workload, repeats)
    for label, result in first_access.items():
        assert result["sha256"] == samples[label]["samples"]["flat"]["cold"]["sha256"]
    assert after["rows"]["octree_brick_pages"] > 0
    assert any(case["samples"]["brick"]["cold"]["reads"]["brick_page_reads"] for case in samples.values())
    return {"archive_sha256": fingerprint, "fresh_assets": build, "migration": {"before": before, "after": after,
            "vacuum_bytes_after": compact_size(paths["brick"], directory / "compact-migration.sqlite3"),
            "first_access": first_access}, "calls": samples}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--results-root", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--output", type=Path, default=Path(__file__).with_name("persisted_results.json"))
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats must be positive")
    out = {"python": platform.python_version(), "sqlite": sqlite3.sqlite_version, "repeats": args.repeats,
           "archives": {}}
    with TemporaryDirectory() as directory:
        for task in ("task07", "task09"):
            temp = Path(directory) / task
            temp.mkdir()
            out["archives"][task] = run_archive(args.results_root / task, temp, args.repeats)
    args.output.write_text(json.dumps(out, indent=2, allow_nan=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
