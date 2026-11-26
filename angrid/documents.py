"""File-backed workspaces and portable, transactionally consistent AnGrid documents."""

from __future__ import annotations

from collections import OrderedDict
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
import json
import re
import sqlite3
import tempfile
from threading import Lock
from uuid import uuid4

from .history import Session
from .store import APPLICATION_ID
from .world import WorldError, read_json, validate_world


EMPTY_WORLD = Path(__file__).resolve().parents[1] / "examples" / "m1" / "empty.json"
DOCUMENT_VERSION = 1
DOCUMENT_ID = re.compile(r"[0-9a-f]{32}")
BLOCK = 1024 * 1024


def valid_name(value):
    if not isinstance(value, str) or not 0 < len(value.strip()) <= 120 or not value.strip().isprintable():
        raise WorldError("document name must contain 1 to 120 printable characters")
    return value.strip()


def read_metadata(db):
    row = db.execute("SELECT format_version,id,name FROM document WHERE singleton=1").fetchone()
    if not row or row[0] != DOCUMENT_VERSION:
        raise WorldError("unsupported AnGrid document version")
    if not isinstance(row[1], str) or (row[1] != "default" and not DOCUMENT_ID.fullmatch(row[1])):
        raise WorldError("invalid AnGrid document identity")
    return {"id": row[1], "name": valid_name(row[2])}


def stamp(db, doc_id, name):
    db.execute("INSERT OR REPLACE INTO document VALUES(1,?,?,?)", (DOCUMENT_VERSION, doc_id, name))


def open_readonly(path):
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    db.execute("PRAGMA trusted_schema=OFF")
    return db


def file_schema(db):
    return {name: sql for name, sql in db.execute(
        "SELECT name,sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%'")}


def validate_file(path, expected_schema):
    """Inspect a closed uploaded snapshot before allowing it to become an editable database."""
    with closing(open_readonly(path)) as db:
        if (db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID or
                db.execute("PRAGMA user_version").fetchone()[0] != 1):
            raise WorldError("expected a native AnGrid document")
        present = file_schema(db)
        required = {"branches", "session", "steps", "checkpoints", "attempts", "receipts", "assets",
                    "geometry_blobs"}
        if not required <= present.keys() or any(expected_schema.get(name) != sql for name, sql in present.items()):
            raise WorldError("unsupported AnGrid document schema")
        if "document" not in present:
            document_metadata = {"name": "Imported document"}
        else:
            row = db.execute("SELECT format_version,id,name FROM document WHERE singleton=1").fetchone()
            if row is None:
                document_metadata = {"name": "Imported document"}
            elif row[0] == DOCUMENT_VERSION:
                document_metadata = read_metadata(db)
            else:
                raise WorldError("unsupported AnGrid document version")
        if db.execute("PRAGMA quick_check").fetchone() != ("ok",) or db.execute("PRAGMA foreign_key_check").fetchone():
            raise WorldError("damaged AnGrid document")
        active = db.execute("SELECT branch,revision FROM session WHERE singleton=1").fetchone()
        branch_rows = db.execute("SELECT name,parent,fork,head,tip,metadata FROM branches").fetchall()
        branches = {name: (parent, fork, head, tip) for name, parent, fork, head, tip, _ in branch_rows}
        if len(branches) != len(branch_rows):
            raise WorldError("duplicate document branches")
        for name, parent, fork, head, tip, raw_metadata in branch_rows:
            branch_metadata = json.loads(raw_metadata)
            if (not isinstance(branch_metadata, dict) or branch_metadata.get("record_format") != 1
                    or branch_metadata.get("branch") != name or branch_metadata.get("parent_branch") != parent
                    or branch_metadata.get("fork_step", 0) != fork or not 0 <= fork <= head <= tip):
                raise WorldError(f"invalid metadata for document branch: {name}")
        if not active or active[0] not in branches or type(active[1]) is not int or active[1] < 0:
            raise WorldError("invalid document session")
        # Snapshot reconstruction walks shared prefixes. Validate the graph before traversing it.
        checked = set()
        for name, (_, _, head, tip) in branches.items():
            current, path_to_root = name, set()
            while current is not None and current not in checked:
                if current in path_to_root:
                    raise WorldError("cyclic document branch ancestry")
                path_to_root.add(current)
                parent, fork, _, current_tip = branches[current]
                if fork < 0 or (parent is None and fork != 0) or (parent and fork > branches[parent][3]):
                    raise WorldError("invalid document branch ancestry")
                count, first, last = db.execute("SELECT count(*),min(n),max(n) FROM steps WHERE branch=?",
                                                (current,)).fetchone()
                if count != current_tip - fork or (count and (first != fork + 1 or last != current_tip)):
                    raise WorldError("document history contains missing steps")
                current = parent
            checked.update(path_to_root)
    return document_metadata


def validate_history(session):
    """Replay every branch from its initial snapshot and compare saved checkpoints."""
    from .history import _apply_step
    store = session._store
    for branch in store.branches():
        world, selection = store.snapshot(branch, 0)
        for index, step in enumerate(store._rows(branch, 1, store.tip(branch), "body"), 1):
            world, selection = _apply_step(world, selection, step, index)
            if index % 32 == 0:
                saved_world, saved_selection = store.snapshot(branch, index)
                if (saved_world, saved_selection) != (world, selection):
                    raise WorldError(f"checkpoint differs from its history in branch {branch} at step {index}")
        tip_world, tip_selection = store.snapshot(branch, store.tip(branch))
        if (tip_world, tip_selection) != (world, selection):
            raise WorldError(f"branch tip differs from its history: {branch}")
        if branch == session.branch:
            current, current_selection = store.snapshot(branch, store.head(branch))
            if (current, current_selection) != (session.world, session.selection):
                raise WorldError("active document snapshot differs from its session")
    focus = store.region_focus()
    if focus is not None:
        try:
            address = {"branch": focus["branch"], "step": focus["step"], "entity_id": focus["entity_id"]}
            if focus.get("part_id") is not None:
                address.update(part_id=focus["part_id"], depth=focus["depth"], morton=focus["morton"])
            resolved = session.invoke("resolve_region", address)
        except (KeyError, TypeError) as exc:
            raise WorldError("invalid saved region focus") from exc
        if resolved["status"] != "ok" or resolved["result"] != focus:
            raise WorldError("saved region focus differs from its historical geometry")


def validate_geometry(session):
    """Check each referenced asset and its source blob before publishing a document copy."""
    from hashlib import sha256
    from .importers import validate_voxel_asset

    checked = set()
    for branch in session._store.branches():
        world, _ = session._store.snapshot(branch, 0)
        for entity in world["entities"]:
            reference = entity.get("geometry_ref")
            if reference:
                check_entity_asset(session, entity, reference, checked, validate_voxel_asset)
        for step in session._store._rows(branch, 1, session._store.tip(branch), "body"):
            for change in step["changes"]:
                entity = change.get("after")
                if entity:
                    reference = entity.get("geometry_ref")
                    if reference:
                        check_entity_asset(session, entity, reference, checked, validate_voxel_asset)
    for reference in checked:
        manifest = session._store.get_asset(reference)
        blob_ref = manifest["source_blob_ref"]
        body = session._store.get_geometry_blob(blob_ref)
        if blob_ref != "sha256:" + sha256(body).hexdigest():
            raise WorldError(f"geometry source digest does not match: {blob_ref}")


def check_entity_asset(session, entity, reference, checked, validate):
    if reference not in checked:
        manifest = validate(session._store.get_asset(reference))
        if manifest.get("asset_ref") != reference:
            raise WorldError(f"geometry asset reference differs: {reference}")
        checked.add(reference)
    manifest = session._store.get_asset(reference)
    if entity.get("local_bounds_m") != manifest.get("voxel_bounds_m"):
        raise WorldError(f"{entity['id']}: bounds differ from its referenced asset")


@dataclass
class Document:
    id: str
    name: str
    path: Path | None
    session: Session | None = None
    session_id: str = field(default_factory=lambda: str(uuid4()))
    opening: Lock = field(default_factory=Lock)
    users: int = 0

    def descriptor(self):
        return {"id": self.id, "name": self.name}


class Documents:
    def __init__(self, default_session, db_path):
        self._temporary = None
        if db_path is None or str(db_path) == ":memory:":
            self._temporary = tempfile.TemporaryDirectory(prefix="angrid-docs-")
            self.directory = Path(self._temporary.name)
        else:
            self.directory = Path(str(db_path) + ".documents")
            self.directory.mkdir(parents=True, exist_ok=True)
        self._lock = Lock()
        self._warm = OrderedDict()
        self._documents = {}
        db = default_session._store.db
        self._schema = file_schema(db)
        if db.execute("SELECT 1 FROM document").fetchone():
            name = read_metadata(db)["name"]
        else:
            name = "默认工作台"
            stamp(db, "default", name)
        self._documents["default"] = Document("default", name, None, default_session)
        for path in sorted(self.directory.glob("*.angrid")):
            if DOCUMENT_ID.fullmatch(path.stem):
                with closing(open_readonly(path)) as reader:
                    meta = read_metadata(reader)
                if meta["id"] != path.stem:
                    raise WorldError("document ID differs from its workspace filename")
                self._documents[path.stem] = Document(path.stem, meta["name"], path)

    def catalog(self):
        with self._lock:
            return {"default_document_id": "default", "documents": [d.descriptor() for d in self._documents.values()]}

    def get(self, doc_id):
        with self._lock:
            return self._documents[doc_id]

    @contextmanager
    def use(self, doc_id):
        doc = self.get(doc_id)
        with self._lock:
            doc.users += 1
            if doc.path is not None:
                self._warm[doc_id] = doc
                self._warm.move_to_end(doc_id)
        try:
            with doc.opening:
                if doc.session is None:
                    doc.session = Session.from_record(None, db_path=doc.path)
                    doc.session.session_id = doc.session_id
            yield doc.session
        finally:
            with self._lock:
                doc.users -= 1
                # Bound idle worlds in RAM. All durable state and receipts live in each file.
                idle = [d for d in self._warm.values() if d.users == 0]
                for stale in idle[:-4]:
                    if stale.session is not None:
                        stale.session.close()
                        stale.session = None
                    del self._warm[stale.id]

    @contextmanager
    def staging_file(self):
        with tempfile.NamedTemporaryFile(dir=self.directory, suffix=".tmp", delete=False) as handle:
            path = Path(handle.name)
        try:
            yield path
        finally:
            path.unlink(missing_ok=True)

    def _publish(self, path, doc_id, name):
        doc = Document(doc_id, name, self.directory / (doc_id + ".angrid"))
        # Only completely populated, closed databases are published or rediscovered on restart.
        path.replace(doc.path)
        with self._lock:
            self._documents[doc.id] = doc
        return doc.descriptor()

    def create(self, name):
        name = valid_name(name)
        doc_id = uuid4().hex
        with self.staging_file() as path:
            with closing(Session(read_json(EMPTY_WORLD), db_path=path)) as session:
                stamp(session._store.db, doc_id, name)
            return self._publish(path, doc_id, name)

    def import_file(self, stream, length):
        doc_id = uuid4().hex
        with self.staging_file() as path:
            with path.open("wb") as output:
                while length:
                    chunk = stream.read(min(length, BLOCK))
                    if not chunk:
                        raise WorldError("incomplete document upload")
                    output.write(chunk)
                    length -= len(chunk)
            try:
                name = validate_file(path, self._schema)["name"]
                with closing(Session.from_record(None, db_path=path)) as session:
                    validate_history(session)
                    validate_geometry(session)
                    with session._store.atomic():
                        stamp(session._store.db, doc_id, name)
                        # Imported copies form a new editing lineage for request retries.
                        session._store.db.execute("DELETE FROM receipts")
            except (sqlite3.DatabaseError, ValueError, KeyError, IndexError, TypeError, StopIteration) as exc:
                raise WorldError(f"invalid AnGrid document: {exc}") from exc
            return self._publish(path, doc_id, name)

    @contextmanager
    def export_file(self, doc_id):
        with self.staging_file() as path:
            with self.use(doc_id) as session, session._lock, closing(sqlite3.connect(path)) as destination:
                session._store.db.backup(destination)
            yield path

    def close(self):
        for doc in self._documents.values():
            if doc.session is not None:
                doc.session.close()
        if self._temporary is not None:
            self._temporary.cleanup()
