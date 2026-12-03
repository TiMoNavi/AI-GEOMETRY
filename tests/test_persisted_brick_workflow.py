"""Exercise the persisted spatial layout through normal editing and document APIs."""

from contextlib import closing
from io import BytesIO
import json
import sqlite3

import pytest

from angrid.application.documents import Documents, EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.world import read_json


PART = {"entity_id": "piece", "part_id": "plate"}


def invoke(session, tool, **arguments):
    reply = session.invoke(tool, arguments, expected_revision=session.revision)
    assert reply["status"] == "ok", reply.get("error")
    return reply["result"]


def plate(session):
    ref = invoke(session, "geometry-create-plate", width_m=1, depth_m=1, thickness_m=1,
                 voxel_size_m=.125)["asset_ref"]
    invoke(session, "instantiate_geometry_asset", asset_ref=ref, entity_id=PART["entity_id"],
           translation_m=[0, 0, 0], base_version=0)
    return ref


def read_snapshot(session, ref, step):
    selection = dict(PART, asset_ref=ref)
    selected = invoke(session, "geometry-select-cells", step=step, selection={
        **selection, "regions": [{"depth": 1, "morton": 0}]}, depth=3, states=["boundary"])
    measured = invoke(session, "geometry-measure-cells", step=step, selection=selection)
    surface = invoke(session, "geometry-read-cell-surface", step=step, **PART, depth=3, morton=0)
    assert selected["selection"]["asset_ref"] == surface["asset_ref"] == ref
    assert selected["step"] == measured["step"] == surface["step"] == step
    assert selected["traversal"]["complete"] and measured["traversal"]["complete"]
    assert surface["page_complete"] and surface["patches"]
    evidence = (selected["cells"], measured["volume_interval_m3"], surface["patches"])
    counters = [result["geometry_reads"] for result in (selected, measured, surface)]
    return evidence, counters


def test_edited_bricks_survive_document_export_import_and_historical_reads(tmp_path):
    project = tmp_path / "workspace.sqlite3"
    with closing(Documents(Session(read_json(EMPTY_WORLD), db_path=project), project)) as documents:
        with documents.use("default") as session:
            original = plate(session)
            before, _ = read_snapshot(session, original, 1)
            edit = invoke(session, "geometry-edit-plate-hole", base_version=1, entity_id=PART["entity_id"],
                          width_m=.5)["step"]["geometry_edit"]
            revised = edit["after_ref"]
            assert edit["before_ref"] == original and revised != original
            after, _ = read_snapshot(session, revised, 2)
            assert before[0] != after[0]
            assert before[1] == [.75 ** 3, 1]
            assert [p["face_id"] for p in before[2]] != [p["face_id"] for p in after[2]]

        with documents.export_file("default") as path:
            saved = path.read_bytes()
        copy = documents.import_file(BytesIO(saved), len(saved))
        with documents.use(copy["id"]) as reopened:
            for ref, step, expected in ((revised, 2, after), (original, 1, before)):
                evidence, (selected, measured, surface) = read_snapshot(reopened, ref, step)
                assert evidence == expected
                assert selected["brick_page_reads"] > 0 and selected["brick_node_lookups"] > 0
                assert measured["brick_node_lookups"] > 0
                assert surface["brick_node_lookups"] > 0


def test_normal_query_upgrades_a_legacy_row_index_then_reopens_cleanly(tmp_path):
    project = tmp_path / "legacy.angrid"
    with closing(Session(read_json(EMPTY_WORLD), db_path=project)) as session:
        ref = plate(session)
        expected, _ = read_snapshot(session, ref, 1)
        logical = invoke(session, "read_geometry_asset", asset_ref=ref)["parts"][0]["octree"]["nodes"]

    # Recreate the original format-1 layout from the immutable source manifest.
    with closing(sqlite3.connect(project)) as db, db:
        part_key, = db.execute("SELECT id FROM octree_parts WHERE asset_ref=?", (ref,)).fetchone()
        db.execute("DROP TABLE octree_brick_pages")
        db.execute("DROP TABLE octree_brick_layouts")
        db.execute("DELETE FROM octree_nodes WHERE part=?", (part_key,))
        db.execute("DELETE FROM octree_surface_refs WHERE part=?", (part_key,))
        db.executemany("INSERT INTO octree_nodes VALUES (?,?,?,?,?)", (
            (part_key, n["depth"], n["morton"], n.get("state"), n.get("child_mask")) for n in logical))
        db.executemany("INSERT INTO octree_surface_refs VALUES (?,?,?,?)", (
            (part_key, n["depth"], n["morton"], json.dumps(n["surface_refs"]))
            for n in logical if "surface_refs" in n))
        db.execute("PRAGMA user_version=1")

    for attempt in range(2):
        with closing(Session.from_record(None, db_path=project)) as reopened:
            if attempt == 0:
                with reopened.locked_store() as store:
                    store.db.execute("""CREATE TEMP TRIGGER interrupt_brick_migration
                        BEFORE INSERT ON octree_brick_pages WHEN EXISTS(SELECT 1 FROM octree_brick_pages)
                        BEGIN SELECT RAISE(ABORT,'interrupted brick migration'); END""")
                    with pytest.raises(sqlite3.IntegrityError, match="interrupted brick migration"):
                        store.read_octree_node(ref, "plate", 3, 0)
                    assert store.db.execute("PRAGMA user_version").fetchone() == (1,)
                    assert store.db.execute("SELECT COUNT(*) FROM octree_brick_layouts").fetchone() == (0,)
                    assert store.db.execute("SELECT COUNT(*) FROM octree_brick_pages").fetchone() == (0,)
                    assert store.db.execute("SELECT COUNT(*) FROM octree_nodes").fetchone() == (len(logical),)
                    assert store.db.execute("SELECT COUNT(*) FROM octree_surface_refs").fetchone() == (
                        sum("surface_refs" in n for n in logical),)
                    store.db.execute("DROP TRIGGER interrupt_brick_migration")
            evidence, counters = read_snapshot(reopened, ref, 1)
            assert evidence == expected
            assert all(reads["brick_node_lookups"] > 0 for reads in counters)
        with closing(sqlite3.connect(project)) as db:
            assert db.execute("PRAGMA user_version").fetchone() == (2,)
            root, = db.execute("SELECT root_depth FROM octree_brick_layouts WHERE part=?", (part_key,)).fetchone()
            assert db.execute("SELECT COUNT(*) FROM octree_nodes WHERE part=? AND depth>?",
                              (part_key, root)).fetchone() == (0,)
            assert db.execute("SELECT COUNT(*) FROM octree_surface_refs WHERE part=? AND depth>?",
                              (part_key, root)).fetchone() == (0,)
            assert db.execute("SELECT COUNT(*) FROM octree_brick_pages WHERE part=?",
                              (part_key,)).fetchone()[0] > 0
