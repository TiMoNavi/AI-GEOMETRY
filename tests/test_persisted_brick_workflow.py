"""Local measurements, saved histories and recovery across persisted brick layouts."""

from contextlib import closing
from io import BytesIO
import json
import sqlite3
from threading import RLock

import pytest

from angrid.application.documents import Documents, EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.world import read_json
from angrid.geometry.assets.native_geometry import generate_plate_asset
from angrid.geometry.assets.voxel_assets import _asset_digest
from angrid.persistence.store import BranchStore


PART = {"entity_id": "piece", "part_id": "plate"}


def test_missing_material_summary_counts_unknown_leaves_inside_bricks():
    asset = generate_plate_asset(width_m=.75, depth_m=.75, thickness_m=.75, voxel_size_m=.125)
    nodes = asset["parts"][0]["octree"]["nodes"]
    leaf = next(n for n in nodes if (n["depth"], n["morton"]) == (3, 192))
    leaf.pop("surface_refs", None)
    leaf["state"] = "unknown"
    ref = asset["asset_ref"] = _asset_digest(asset)
    with closing(BranchStore()) as store:
        store.put_asset(ref, asset)
        assert store.db.execute("SELECT count(*) FROM octree_nodes WHERE state='unknown'").fetchone() == (0,)
        store.db.execute("UPDATE octree_query_parts SET metadata=json_remove(metadata,'$.indexed_unknown_leaf_count')")
        index = store.indexed_asset(ref, RLock())
        assert index.read_node("plate", 3, 192) == {"state": "unknown"}
        assert index["parts"][0]["indexed_unknown_leaf_count"] == 1
        assert store.db.execute("SELECT json_extract(metadata,'$.indexed_unknown_leaf_count') "
                                "FROM octree_query_parts").fetchone() == (1,)


def invoke(session, tool, **arguments):
    reply = session.invoke(tool, arguments, expected_revision=session.revision)
    assert reply["status"] == "ok", reply.get("error")
    return reply["result"]


def plate(session):
    ref = invoke(session, "geometry-create-plate", width_m=.75, depth_m=.75, thickness_m=.75,
                 voxel_size_m=.125)["asset_ref"]
    invoke(session, "instantiate_geometry_asset", asset_ref=ref, entity_id=PART["entity_id"],
           translation_m=[0, 0, 0], base_version=0)
    return ref


def read_snapshot(session, ref, step):
    region = {**PART, "asset_ref": ref, "regions": [{"depth": 1, "morton": 3}]}
    selected = invoke(session, "geometry-select-cells", step=step, selection=region, depth=3, states=["boundary"])
    measured = invoke(session, "geometry-measure-cells", step=step, selection=region)
    surface = invoke(session, "geometry-read-cell-surface", step=step, **PART, depth=3, morton=192)
    assert selected["selection"]["asset_ref"] == surface["asset_ref"] == ref
    assert selected["step"] == measured["step"] == surface["step"] == step
    assert selected["traversal"]["complete"] and measured["traversal"]["complete"]
    assert surface["page_complete"] and surface["patches"]
    evidence = selected["cells"], measured["volume_interval_m3"], surface["patches"]
    counters = [result["geometry_reads"] for result in (selected, measured, surface)]
    return evidence, counters


def test_edited_bricks_survive_document_export_import_and_historical_reads(tmp_path):
    project = tmp_path / "workspace.sqlite3"
    with closing(Documents(Session(read_json(EMPTY_WORLD), db_path=project), project)) as documents:
        with documents.use("default") as session:
            original = plate(session)
            before, _ = read_snapshot(session, original, 1)
            edit = invoke(session, "geometry-edit-plate-hole", base_version=1, entity_id=PART["entity_id"],
                          width_m=.375)["step"]["geometry_edit"]
            revised = edit["after_ref"]
            assert edit["before_ref"] == original and revised != original
            after, _ = read_snapshot(session, revised, 2)
            assert before[0] != after[0]
            assert before[1] == [.005859375, .03125] and after[1] == [0, .03125]
            assert [p["face_id"] for p in before[2]] != [p["face_id"] for p in after[2]]

        with documents.export_file("default") as path:
            saved = path.read_bytes()
        copied = documents.import_file(BytesIO(saved), len(saved))
        with documents.use(copied["id"]) as reopened:
            for ref, step, expected in ((revised, 2, after), (original, 1, before)):
                evidence, counters = read_snapshot(reopened, ref, step)
                assert evidence == expected
                assert sum(c.get("brick_page_reads", 0) for c in counters) > 0
                assert sum(c.get("brick_node_lookups", 0) for c in counters) > 0


@pytest.mark.parametrize("compact", [False, True], ids=["flat", "planar"])
def test_legacy_indexes_migrate_atomically_and_survive_reopen(tmp_path, compact):
    project = tmp_path / "legacy.angrid"
    with closing(Session(read_json(EMPTY_WORLD), db_path=project)) as session:
        ref = plate(session)
        expected, _ = read_snapshot(session, ref, 1)
        logical = invoke(session, "read_geometry_asset", asset_ref=ref)

    with closing(sqlite3.connect(project)) as db, db:
        part_key, = db.execute("SELECT id FROM octree_parts WHERE asset_ref=?", (ref,)).fetchone()
        physical = json.loads(db.execute("SELECT manifest FROM assets WHERE id=?", (ref,)).fetchone()[0])
        assert physical["parts"][0]["octree"]["planar_blocks"]
        # Recreate the older SQL layout, both before and after planar compression.
        nodes = (physical if compact else logical)["parts"][0]["octree"]["nodes"]
        if not compact:
            db.execute("UPDATE assets SET manifest=? WHERE id=?", (json.dumps(logical), ref))
            db.execute("DELETE FROM octree_planar_blocks")
        db.execute("DROP TABLE octree_brick_pages")
        db.execute("DROP TABLE octree_brick_layouts")
        db.execute("DELETE FROM octree_nodes")
        db.execute("DELETE FROM octree_surface_refs")
        db.executemany("INSERT INTO octree_nodes VALUES (?,?,?,?,?)", (
            (part_key, n["depth"], n["morton"], n.get("state"), n.get("child_mask")) for n in nodes))
        db.executemany("INSERT INTO octree_surface_refs VALUES (?,?,?,?)", (
            (part_key, n["depth"], n["morton"], json.dumps(n["surface_refs"], separators=(",", ":")))
            for n in nodes if "surface_refs" in n))
        db.execute("PRAGMA user_version=1")
        old_blocks = db.execute("SELECT * FROM octree_planar_blocks ORDER BY part,depth,morton").fetchall()

    for attempt in range(2):
        with closing(Session.from_record(None, db_path=project)) as reopened:
            if attempt == 0:
                with reopened.locked_store() as store:
                    store.db.execute("""CREATE TEMP TRIGGER interrupt_brick_migration
                        BEFORE INSERT ON octree_brick_pages WHEN EXISTS(SELECT 1 FROM octree_brick_pages)
                        BEGIN SELECT RAISE(ABORT,'interrupted brick migration'); END""")
                    with pytest.raises(sqlite3.IntegrityError, match="interrupted brick migration"):
                        store.read_octree_node(ref, "plate", 3, 192)
                    assert store.db.execute("PRAGMA user_version").fetchone() == (1,)
                    assert store.db.execute("SELECT COUNT(*) FROM octree_brick_layouts").fetchone() == (0,)
                    assert store.db.execute("SELECT COUNT(*) FROM octree_brick_pages").fetchone() == (0,)
                    assert store.db.execute("SELECT COUNT(*) FROM octree_nodes").fetchone() == (len(nodes),)
                    assert store.db.execute("SELECT COUNT(*) FROM octree_surface_refs").fetchone() == (
                        sum("surface_refs" in n for n in nodes),)
                    assert store.db.execute("SELECT * FROM octree_planar_blocks ORDER BY part,depth,morton").fetchall() == old_blocks
                    store.db.execute("DROP TRIGGER interrupt_brick_migration")
            evidence, counters = read_snapshot(reopened, ref, 1)
            assert evidence == expected
            assert counters[0]["brick_node_lookups"] > 0
        with closing(sqlite3.connect(project)) as db:
            assert db.execute("PRAGMA user_version").fetchone() == (3,)
            assert db.execute("SELECT root_depth FROM octree_brick_layouts WHERE part=?", (part_key,)).fetchone() == (1,)
            assert db.execute("SELECT COUNT(*) FROM octree_brick_pages WHERE part=?", (part_key,)).fetchone()[0] >= 2
            assert db.execute("SELECT COUNT(*) FROM octree_nodes WHERE part=? AND depth=3 AND morton=?",
                              (part_key, 192)).fetchone() == (0,)
