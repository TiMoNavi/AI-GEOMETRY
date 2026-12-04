"""Validate portable files across legacy, experimental and current spatial indexes."""

from contextlib import closing
from io import BytesIO
import json
import sqlite3
from threading import RLock

import pytest

from angrid.application.documents import Documents, EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.errors import WorldError
from angrid.core.world import read_json
from angrid.geometry.assets.brick_pages import brick_layout
from angrid.geometry.assets.native_geometry import generate_plate_asset
from angrid.persistence.document_format import file_schema, validate_file


@pytest.fixture
def archive(tmp_path):
    path = tmp_path / "archive.angrid"
    asset = generate_plate_asset(width_m=.75, depth_m=.75, thickness_m=.75, voxel_size_m=.125)
    with closing(Session(read_json(EMPTY_WORLD), db_path=path)) as session, session.locked_store() as store:
        store.put_asset(asset["asset_ref"], asset)
        schema = file_schema(store.db)
        assert store.db.execute("SELECT COUNT(DISTINCT payload) FROM octree_brick_pages").fetchone()[0] >= 2
        assert store.db.execute("SELECT COUNT(*) FROM octree_planar_blocks").fetchone()[0] > 0
    return path, schema, asset


def replace_node_rows(db, key, nodes):
    db.execute("DELETE FROM octree_nodes WHERE part=?", (key,))
    db.execute("DELETE FROM octree_surface_refs WHERE part=?", (key,))
    db.executemany("INSERT INTO octree_nodes VALUES (?,?,?,?,?)", (
        (key, n["depth"], n["morton"], n.get("state"), n.get("child_mask")) for n in nodes))
    db.executemany("INSERT INTO octree_surface_refs VALUES (?,?,?,?)", (
        (key, n["depth"], n["morton"], json.dumps(n["surface_refs"])) for n in nodes if "surface_refs" in n))


def import_and_check_assets(path, workspace, assets):
    with closing(Documents(Session(read_json(EMPTY_WORLD), db_path=workspace), workspace)) as documents:
        data = path.read_bytes()
        imported = documents.import_file(BytesIO(data), len(data))
        with documents.use(imported["id"]) as session, session.locked_store() as store:
            for asset in assets:
                ref = asset["asset_ref"]
                assert store.get_asset(ref) == asset
                index = store.indexed_asset(ref, RLock(), include_surface=True)
                for part in asset["parts"]:
                    for node in part["octree"]["nodes"]:
                        assert index.read_node(part["part_id"], node["depth"], node["morton"]) == {
                            k: v for k, v in node.items() if k not in ("depth", "morton")}


def test_public_import_accepts_hybrid_and_unmigrated_legacy_parts(archive, tmp_path):
    path, _, first = archive
    second = generate_plate_asset(width_m=1., depth_m=.75, thickness_m=.75, voxel_size_m=.125)
    with closing(Session.from_record(None, db_path=path)) as session, session.locked_store() as store:
        store.put_asset(second["asset_ref"], second)
        key, raw = store.db.execute("""SELECT p.id,a.manifest FROM octree_parts p JOIN assets a ON a.id=p.asset_ref
                                       WHERE a.id=?""", (second["asset_ref"],)).fetchone()
        compact = json.loads(raw)["parts"][0]["octree"]
        assert compact["planar_blocks"]
        with store.atomic():
            store.db.execute("DELETE FROM octree_brick_pages WHERE part=?", (key,))
            store.db.execute("DELETE FROM octree_brick_layouts WHERE part=?", (key,))
            replace_node_rows(store.db, key, compact["nodes"])
            # The oldest manifests stay canonical when the v1 block index is rebuilt on demand.
            store.db.execute("UPDATE assets SET manifest=? WHERE id=?", (json.dumps(second), second["asset_ref"]))
    import_and_check_assets(path, tmp_path / "workspace.db", [first, second])


def test_known_archive_tables_are_allowed_only_with_their_exact_schema(archive):
    path, schema, _ = archive
    known_tables = {"project_geometry_settings", "project_task", "project_attachments",
                    "octree_planar_blocks", "octree_boundary_blocks"}
    older_destination_schema = {name: sql for name, sql in schema.items() if name not in known_tables}
    validate_file(path, older_destination_schema)

    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TABLE project_task")
        db.execute("CREATE TABLE project_task (singleton INTEGER PRIMARY KEY, body BLOB NOT NULL)")
    with pytest.raises(WorldError, match="unsupported AnGrid document schema"):
        validate_file(path, older_destination_schema)


def test_public_import_accepts_v2_full_bricks_over_a_compressed_manifest(archive, tmp_path):
    path, _, asset = archive
    with closing(sqlite3.connect(path)) as db, db:
        key, = db.execute("SELECT id FROM octree_parts").fetchone()
        for table in ("octree_planar_blocks", "octree_boundary_blocks", "octree_brick_pages"):
            db.execute(f"DELETE FROM {table}")
        depth, nodes, pages = brick_layout(asset["parts"][0]["octree"])
        db.execute("UPDATE octree_brick_layouts SET root_depth=?", (depth,))
        db.executemany("INSERT INTO octree_brick_pages VALUES (?,?,?)", ((key, m, b) for _, m, b in pages))
        replace_node_rows(db, key, nodes)
        db.execute("PRAGMA user_version=2")
    import_and_check_assets(path, tmp_path / "workspace.db", [asset])


@pytest.mark.parametrize("has_index", [True, False], ids=["legacy-index", "index-rebuild"])
def test_legacy_partial_plane_compression_survives_migration_and_public_import(archive, tmp_path, has_index):
    path, schema, asset = archive
    with closing(sqlite3.connect(path)) as db, db:
        key, = db.execute("SELECT id FROM octree_parts").fetchone()
        physical = json.loads(db.execute("SELECT manifest FROM assets").fetchone()[0])
        tree = physical["parts"][0]["octree"]
        block = tree["planar_blocks"][0]
        depth, root = block["depth"], block["morton"]
        # Historical encoders could select fewer virtual subtrees for the exact same asset.
        tree["planar_blocks"] = [block]
        tree["nodes"] = [n for n in asset["parts"][0]["octree"]["nodes"]
                         if n["depth"] <= depth or n["morton"] >> (3 * (n["depth"] - depth)) != root]
        db.execute("UPDATE assets SET manifest=?", (json.dumps(physical),))
        db.execute("DELETE FROM octree_planar_blocks WHERE depth!=? OR morton!=?", (depth, root))
        db.execute("DELETE FROM octree_brick_pages")
        db.execute("DELETE FROM octree_brick_layouts")
        replace_node_rows(db, key, tree["nodes"])
        if not has_index:
            for table in ("octree_planar_blocks", "octree_nodes", "octree_surface_refs", "octree_query_parts",
                          "octree_query_assets", "surface_faces", "surface_face_sets", "octree_parts"):
                db.execute(f"DELETE FROM {table}")
        db.execute("PRAGMA user_version=1")
    import_and_check_assets(path, tmp_path / "legacy_import.db", [asset])
    with closing(Session.from_record(None, db_path=path)) as session, session.locked_store() as store:
        store.indexed_asset(asset["asset_ref"], RLock())
        assert store.db.execute("PRAGMA user_version").fetchone() == (3,)
    validate_file(path, schema)
    import_and_check_assets(path, tmp_path / "workspace.db", [asset])


@pytest.mark.parametrize("mutation", [
    "DELETE FROM octree_brick_pages WHERE morton=(SELECT min(morton) FROM octree_brick_pages)",
    "INSERT INTO octree_brick_pages SELECT part,999999,payload FROM octree_brick_pages LIMIT 1",
    "UPDATE octree_brick_layouts SET root_depth=root_depth+1",
    "UPDATE octree_nodes SET child_mask=0 WHERE depth=0",
    "INSERT INTO octree_surface_refs SELECT id,0,0,'[0]' FROM octree_parts",
    "DELETE FROM octree_brick_layouts",
    "DELETE FROM octree_planar_blocks",
    "PRAGMA user_version=1",
    "PRAGMA user_version=2",
])
def test_invalid_brick_file_is_rejected_before_migration(archive, mutation):
    path, schema, _ = archive
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(mutation)
    with pytest.raises(WorldError):
        validate_file(path, schema)


def test_removed_layout_and_pages_cannot_be_interpreted_as_a_legacy_index(archive):
    path, schema, _ = archive
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DELETE FROM octree_brick_pages")
        db.execute("DELETE FROM octree_brick_layouts")
    with pytest.raises(WorldError):
        validate_file(path, schema)


def test_substituted_checksummed_page_is_rejected(archive):
    path, schema, _ = archive
    with closing(sqlite3.connect(path)) as db, db:
        first, second = db.execute("SELECT min(morton),payload FROM octree_brick_pages GROUP BY payload LIMIT 2")
        db.execute("UPDATE octree_brick_pages SET payload=? WHERE morton=?", (second[1], first[0]))
    with pytest.raises(WorldError, match="differs from its manifest"):
        validate_file(path, schema)
