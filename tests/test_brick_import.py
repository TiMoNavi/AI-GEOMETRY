from contextlib import closing
from io import BytesIO
from pathlib import Path
import sqlite3

import pytest

from angrid.application.documents import Documents
from angrid.application.session import Session
from angrid.core.errors import WorldError
from angrid.core.world import read_json
from angrid.persistence.document_format import file_schema, validate_file


@pytest.fixture
def archive(tmp_path):
    path = tmp_path / "snapshot.angrid"
    world = read_json(Path(__file__).resolve().parents[1] / "examples/m1/empty.json")
    with closing(Session(world, db_path=path)) as session:
        plate = session.invoke("geometry-create-plate", {}, expected_revision=session.revision)
        assert plate["status"] == "ok"
        schema = file_schema(session._store.db)
        assert session._store.db.execute("SELECT count(*) FROM octree_brick_pages").fetchone()[0] > 1
    return path, schema


def test_exported_brick_file_passes_public_upload(archive, tmp_path):
    path, _ = archive
    workspace = tmp_path / "workspace.db"
    world = read_json(Path(__file__).resolve().parents[1] / "examples/m1/empty.json")
    with closing(Documents(Session(world, db_path=workspace), workspace)) as docs:
        data = path.read_bytes()
        copied = docs.import_file(BytesIO(data), len(data))
        with docs.use(copied["id"]) as session:
            with session.locked_store() as store:
                assert store.db.execute("SELECT count(*) FROM octree_brick_pages").fetchone()[0] > 1


@pytest.mark.parametrize("mutation", [
    "DELETE FROM octree_brick_pages WHERE morton=(SELECT min(morton) FROM octree_brick_pages)",
    "INSERT INTO octree_brick_pages SELECT part,999999,payload FROM octree_brick_pages LIMIT 1",
    "UPDATE octree_brick_layouts SET root_depth=root_depth+1",
    "UPDATE octree_nodes SET child_mask=0 WHERE depth=0",
    "INSERT INTO octree_surface_refs SELECT id,0,0,'[0]' FROM octree_parts",
    "DELETE FROM octree_brick_layouts",
    "PRAGMA user_version=1",
    "CREATE TABLE project_task(singleton INTEGER PRIMARY KEY, body BLOB NOT NULL)",
])
def test_modified_brick_file_is_not_published(archive, mutation):
    path, schema = archive
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(mutation)
    with pytest.raises(WorldError):
        validate_file(path, schema)


def test_substituted_checksummed_page_is_rejected(archive):
    path, schema = archive
    with closing(sqlite3.connect(path)) as db, db:
        first, second = db.execute("SELECT min(morton),payload FROM octree_brick_pages GROUP BY payload LIMIT 2")
        db.execute("UPDATE octree_brick_pages SET payload=? WHERE morton=?", (second[1], first[0]))
    with pytest.raises(WorldError, match="differs from its manifest"):
        validate_file(path, schema)
