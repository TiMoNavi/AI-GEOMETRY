"""File-backed workspaces and portable, transactionally consistent AnGrid documents."""

from __future__ import annotations

from collections import OrderedDict
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
import sqlite3
import tempfile
from threading import Lock
from time import monotonic
from uuid import NAMESPACE_URL, uuid4, uuid5

from .session import Session
from ..persistence.document_format import (
    DOCUMENT_ID, archive_finding_evidence, default_document, document_metadata, identify_copy, valid_name,
    validate_file, validate_geometry, validate_history,
)
from ..core.errors import WorldError
from ..core.world import new_world
from ..persistence.project_data import create_task, migrate_workspace_data, validate_project_data


EMPTY_WORLD = Path(__file__).resolve().parents[2] / "examples" / "m1" / "empty.json"
BLOCK = 1024 * 1024
EDITOR_LEASE_SECONDS = 30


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
        self.evidence_lookup = None
        self._temporary = None
        if db_path is None or str(db_path) == ":memory:":
            self._temporary = tempfile.TemporaryDirectory(prefix="angrid-docs-")
            self.directory = Path(self._temporary.name)
            self.default_document_path = None
        else:
            self.default_document_path = Path(db_path).resolve()
            self.directory = Path(str(db_path) + ".documents").resolve()
            self.directory.mkdir(parents=True, exist_ok=True)
        self._lock = Lock()
        self._warm = OrderedDict()
        self._documents = {}
        self._editor_leases = {}
        with default_session.locked_store() as store:
            migrate_workspace_data(store, self.directory, "default")
            self._schema, name = default_document(store)
        self._documents["default"] = Document("default", name, None, default_session)
        for path in sorted(self.directory.glob("*.angrid")):
            if DOCUMENT_ID.fullmatch(path.stem):
                meta = document_metadata(path)
                if meta["id"] != path.stem:
                    raise WorldError("document ID differs from its workspace filename")
                self._documents[path.stem] = Document(path.stem, meta["name"], path)

    def catalog(self):
        with self._lock:
            return {
                "default_document_id": "default",
                "default_document_path": str(self.default_document_path) if self.default_document_path else None,
                "project_directory": str(self.directory) if self._temporary is None else None,
                "documents": [d.descriptor() for d in self._documents.values()],
            }

    def get(self, doc_id):
        with self._lock:
            return self._documents[doc_id]

    def acquire_editor(self, doc_id, owner_id):
        """Claim one document for a browser page, or renew that page's claim."""
        with self._lock:
            self._documents[doc_id]
            now = monotonic()
            lease = self._editor_leases.get(doc_id)
            if lease is not None and lease[1] <= now:
                del self._editor_leases[doc_id]
                lease = None
            if lease is not None and lease[0] != owner_id:
                return False
            self._editor_leases[doc_id] = (owner_id, now + EDITOR_LEASE_SECONDS)
            return True

    def renew_editor(self, doc_id, owner_id):
        with self._lock:
            now = monotonic()
            lease = self._editor_leases.get(doc_id)
            if lease is None or lease[0] != owner_id or lease[1] <= now:
                if lease is not None and lease[1] <= now:
                    del self._editor_leases[doc_id]
                return False
            self._editor_leases[doc_id] = (owner_id, now + EDITOR_LEASE_SECONDS)
            return True

    def release_editor(self, doc_id, owner_id):
        with self._lock:
            lease = self._editor_leases.get(doc_id)
            if lease is not None and lease[0] == owner_id:
                del self._editor_leases[doc_id]

    def browser_editor_allowed(self, doc_id, owner_id):
        """Fence stale browser pages after their lease expires or changes owner."""
        with self._lock:
            lease = self._editor_leases.get(doc_id)
            if lease is None:
                return owner_id is None
            if lease[1] <= monotonic():
                del self._editor_leases[doc_id]
                return False
            return owner_id is not None and lease[0] == owner_id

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
                    session = Session.from_record(None, db_path=doc.path)
                    try:
                        with session.locked_store() as store:
                            migrate_workspace_data(store, self.directory, doc_id)
                    except BaseException:
                        session.close()
                        raise
                    session.session_id = doc.session_id
                    doc.session = session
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

    def create(self, name, *, doc_id=None, operation=None, task=None, solution_guidance=""):
        name = valid_name(name)
        doc_id = doc_id or uuid4().hex
        with self.staging_file() as path:
            with closing(Session(new_world(), db_path=path)) as session:
                with session.locked_store() as store:
                    identify_copy(store, doc_id, name, operation=operation)
                    if task is not None:
                        with store.atomic():
                            create_task(store.db, *task, solution_guidance=solution_guidance)
            return self._publish(path, doc_id, name)

    def workspace_tool(self, source_id, source_session, tool, args, call_id, request_key):
        if tool not in ("create_project", "branch_project"):
            raise WorldError(f"unknown workspace tool: {tool}")
        allowed = {"name"} if tool == "create_project" else {"name", "source_branch", "step"}
        if set(args) - allowed:
            raise WorldError("workspace tool received unsupported arguments")
        doc_id = uuid5(NAMESPACE_URL, f"angrid:{source_id}:{tool}:{call_id}").hex
        operation_id = f"workspace:{tool}:{call_id}"
        name = valid_name(args.get("name"))
        result = {"document": {"id": doc_id, "name": name}, "url": f"/project/{doc_id}/"}
        if tool == "branch_project":
            with source_session.locked_store() as store:
                source_branch = args.get("source_branch", source_session.branch)
                if not isinstance(source_branch, str) or source_branch not in store.branches():
                    raise WorldError(f"unknown source branch: {source_branch}")
                step = args.get("step", store.head(source_branch))
                if type(step) is not int or not 0 <= step <= store.tip(source_branch):
                    raise WorldError("step is outside the source branch history")
            source_name = self.get(source_id).name
            result["source"] = {"id": source_id, "name": source_name,
                                "branch": source_branch, "step": step}

        try:
            self.get(doc_id)
        except KeyError:
            pass
        else:
            with self.use(doc_id) as existing, existing.locked_store() as store:
                receipt = store.get_receipt(operation_id)
            if receipt is None or receipt[0] != request_key:
                raise WorldError("call_id_conflict: this workspace operation already created another project")
            return receipt[1]

        receipt = (operation_id, request_key, result)
        if tool == "create_project":
            self.create(name, doc_id=doc_id, operation=receipt)
            return result

        with self.staging_file() as path:
            with source_session.locked_store() as source:
                source.backup_to(path)
            with closing(Session.from_record(None, db_path=path)) as forked, forked.locked_store() as store:
                archive_finding_evidence(store.db, source_id, self.evidence_lookup)
                identify_copy(store, doc_id, name, operation=receipt, position=(source_branch, step))
            self._publish(path, doc_id, name)
        return result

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
                metadata = validate_file(path, self._schema)
                name = metadata["name"]
                with closing(Session.from_record(None, db_path=path)) as session, session.locked_store() as store:
                    validate_history(session, store)
                    validate_geometry(store)
                    validate_project_data(store.db)
                    archive_finding_evidence(store.db, metadata.get("id"))
                    identify_copy(store, doc_id, name)
            except (sqlite3.DatabaseError, ValueError, KeyError, IndexError, TypeError, StopIteration) as exc:
                raise WorldError(f"invalid AnGrid document: {exc}") from exc
            return self._publish(path, doc_id, name)

    @contextmanager
    def export_file(self, doc_id):
        with self.staging_file() as path:
            with self.use(doc_id) as session, session.locked_store() as store:
                store.backup_to(path)
            with closing(sqlite3.connect(path)) as db, db:
                archive_finding_evidence(db, doc_id, self.evidence_lookup)
            yield path

    def close(self):
        for doc in self._documents.values():
            if doc.session is not None:
                doc.session.close()
        if self._temporary is not None:
            self._temporary.cleanup()
