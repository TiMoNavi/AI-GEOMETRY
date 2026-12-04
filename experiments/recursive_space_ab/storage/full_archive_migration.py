"""Migrate every archived contest project in isolation and verify a public round trip."""

import argparse
from collections import Counter
from contextlib import closing
from hashlib import file_digest, sha256
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from threading import RLock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from angrid.application.documents import Documents
from angrid.application.session import Session
from angrid.persistence.document_format import open_readonly
from angrid.persistence.store import BRICK_DB_VERSION


def file_hash(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def verify(condition, message):
    if not condition:
        raise ValueError(message)


def update(digest, item):
    raw = item if isinstance(item, bytes) else json.dumps(item, sort_keys=True, separators=(",", ":")).encode()
    digest.update(len(raw).to_bytes(8, "little"))
    digest.update(raw)


def stable_contents(db):
    """Leave workspace-specific identity, tool receipts and copy bookkeeping outside this digest."""
    queries = {
        "assets": "SELECT id,manifest FROM assets ORDER BY id",
        "blobs": "SELECT id,body FROM geometry_blobs ORDER BY id",
        "faces": """SELECT p.asset_ref,p.part_id,f.face_id,f.vertices FROM surface_faces f
                    JOIN octree_parts p ON p.id=f.part ORDER BY p.asset_ref,p.part_id,f.face_id""",
        "branches": "SELECT * FROM branches ORDER BY name",
        "steps": "SELECT * FROM steps ORDER BY branch,n",
        "attempts": "SELECT * FROM attempts ORDER BY rowid",
        "checkpoints": "SELECT * FROM checkpoints ORDER BY branch,n",
        "session": "SELECT * FROM session",
        "focus": "SELECT * FROM region_focus",
        "attachments": "SELECT file,data FROM project_attachments ORDER BY file",
    }
    digest = sha256()
    counts = {}
    for name, query in queries.items():
        update(digest, name)
        counts[name] = 0
        for row in db.execute(query):
            counts[name] += 1
            for value in row:
                update(digest, value)
    return digest.hexdigest(), counts


def world_history(store):
    digest = sha256()
    snapshots = 0
    visible_at_head = set()
    for branch in store.branches():
        for step in range(store.tip(branch) + 1):
            world, selection = store.snapshot(branch, step)
            update(digest, (branch, step, world, selection))
            snapshots += 1
            if step == store.head(branch):
                visible_at_head.update(e["geometry_ref"] for e in world["entities"] if e.get("geometry_ref"))
    return digest.hexdigest(), snapshots, visible_at_head


def read_all_assets(store):
    counts = Counter()
    refs = set()
    for ref, in store.db.execute("SELECT id FROM assets ORDER BY id"):
        manifest = store.get_asset(ref)
        if manifest.get("kind") != "voxel_octree":
            continue
        refs.add(ref)
        # A normal indexed read is the lazy migration entry point. Request all parts explicitly here.
        indexed = store.indexed_asset(ref, RLock(), include_surface=True)
        part_names = {p["part_id"] for p in indexed["parts"]}
        verify(part_names == {p["part_id"] for p in manifest["parts"]}, f"part inventory differs: {ref}")
        for part in manifest["parts"]:
            counts["parts"] += 1
            name = part["part_id"]
            for node in part["octree"]["nodes"]:
                depth, code = node["depth"], node["morton"]
                value = {k: node[k] for k in ("state", "child_mask", "surface_refs") if k in node}
                verify(indexed.read_node(name, depth, code) == value, f"indexed node differs: {ref} {name} {depth}/{code}")
                counts["nodes"] += 1
                counts["face_ids"] += len(node.get("surface_refs", ()))
                if "child_mask" in node:
                    for octant in range(8):
                        if not node["child_mask"] & (1 << octant):
                            child = code * 8 + octant
                            verify(indexed.read_node(name, depth + 1, child) is None,
                                   f"unexpected child: {ref} {name} {depth + 1}/{child}")
                            counts["implicit_children"] += 1
    layout_count, = store.db.execute("SELECT COUNT(*) FROM octree_brick_layouts").fetchone()
    verify(layout_count == counts["parts"], "part without a persisted layout")
    return counts, refs


def physical(db):
    tables = {name for name, in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    names = ("octree_nodes", "octree_planar_blocks", "octree_boundary_blocks", "octree_brick_pages")
    return {t: db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] if t in tables else 0 for t in names}


def run_project(path, output_dir):
    record = {"file": path.relative_to(ROOT).as_posix(), "source_sha256": file_hash(path)}
    stage = "source"
    try:
        with closing(open_readonly(path)) as db:
            record["version_before"], = db.execute("PRAGMA user_version").fetchone()
            content_digest, row_counts = stable_contents(db)
            record["physical_before"] = physical(db)
        with TemporaryDirectory(prefix="angrid-archive-migration-") as work:
            copy = Path(work) / "source.angrid"
            shutil.copyfile(path, copy)
            with closing(Documents(Session.from_record(None, db_path=copy), copy)) as docs:
                with docs.use("default") as session, session.locked_store() as store:
                    history = world_history(store)
                    stage = "migration"
                    counts, refs = read_all_assets(store)
                    record.update(counts, octree_assets=len(refs), assets_absent_from_branch_heads=len(refs - history[2]),
                                  snapshots=history[1], snapshots_sha256=history[0], stored_faces=row_counts["faces"],
                                  immutable_contents_sha256=content_digest)
                    record["physical_after"] = physical(store.db)
                    record["version_after"], = store.db.execute("PRAGMA user_version").fetchone()
                    verify(record["version_after"] == BRICK_DB_VERSION, "database version did not migrate")
                    verify(stable_contents(store.db) == (content_digest, row_counts), "migration changed source records")
                stage = "export"
                with docs.export_file("default") as exported:
                    stage = "public_import"
                    with exported.open("rb") as stream:
                        desc = docs.import_file(stream, exported.stat().st_size)
                    if output_dir is not None:
                        candidate = Path(work) / "verified.angrid"
                        shutil.copyfile(exported, candidate)
                stage = "imported_readback"
                with docs.use(desc["id"]) as reopened, reopened.locked_store() as store:
                    verify(stable_contents(store.db) == (content_digest, row_counts), "round trip changed source records")
                    verify(world_history(store) == history, "round trip changed branch history")
                    verify(read_all_assets(store) == (counts, refs), "round trip changed indexed geometry")
                    verify(physical(store.db) == record["physical_after"], "round trip changed physical layout")
                if output_dir is not None:
                    stage = "retain_verified_export"
                    relative = path.relative_to(ROOT / "result")
                    destination = output_dir / relative
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    if not destination.exists():
                        with TemporaryDirectory(dir=destination.parent) as staging:
                            staged = Path(staging) / destination.name
                            shutil.copyfile(candidate, staged)
                            staged.replace(destination)
                    digest = file_hash(candidate)
                    verify(file_hash(destination) == digest, f"existing output differs: {destination}")
                    record.update(saved_project=relative.as_posix(), saved_project_sha256=digest)
        record["status"] = "passed"
    except Exception as error:
        record.update(status="failed", stage=stage, error=f"{type(error).__name__}: {error}")
    record["source_unchanged"] = file_hash(path) == record["source_sha256"]
    verify(record["source_unchanged"], f"source changed: {path}")
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path(__file__).with_name("full_archive_migration.json"))
    parser.add_argument("--output-dir", type=Path,
                        help="Keep verified exports, retaining task/child paths, e.g. outputs/contest-v3")
    args = parser.parse_args()
    if args.output_dir is not None:
        args.output_dir = args.output_dir.resolve()
        if args.output_dir.is_relative_to(ROOT / "result"):
            parser.error("choose a destination outside the original result directory")
    results = []
    for num in range(1, 11):
        task = ROOT / "result" / f"task{num:02d}"
        verify((task / "project.angrid").is_file(), f"missing main project in {task}")
        for path in sorted(task.rglob("*.angrid")):
            result = run_project(path, args.output_dir)
            results.append(result)
            print(result["file"], result["status"], result.get("error", ""), flush=True)
    passed = [r for r in results if r["status"] == "passed"]
    keys = ("octree_assets", "assets_absent_from_branch_heads", "parts", "nodes", "implicit_children",
            "face_ids", "stored_faces", "snapshots")
    totals = {k: sum(r.get(k, 0) for r in passed) for k in keys}
    report = {"archives": len(results), "passed": len(passed), "totals_for_passed_archives": totals,
              "count_scope": "Per project copy, including shared source assets in different archives. "
                             "nodes and implicit_children count addresses once, checked after migration and after import.",
              "results": results}
    if args.output_dir is not None:
        report["saved_project_root"] = (args.output_dir.relative_to(ROOT).as_posix()
                                        if args.output_dir.is_relative_to(ROOT) else str(args.output_dir))
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return int(len(passed) != len(results))


if __name__ == "__main__":
    raise SystemExit(main())
