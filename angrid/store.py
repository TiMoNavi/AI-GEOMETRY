"""SQLite storage for branch-local steps, shared history prefixes and replay checkpoints."""

from contextlib import contextmanager
from base64 import b64decode, b64encode
from hashlib import sha256
import json
import sqlite3

from .world import WorldError, validate_world


CHECKPOINT_INTERVAL = 32
APPLICATION_ID = 0x41475244  # AGRD

SCHEMA = """
CREATE TABLE branches (
    name TEXT PRIMARY KEY, parent TEXT REFERENCES branches(name), fork INTEGER NOT NULL,
    head INTEGER NOT NULL, tip INTEGER NOT NULL, metadata TEXT NOT NULL,
    CHECK (0 <= head AND head <= tip AND fork <= tip)
);
CREATE TABLE session (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    branch TEXT NOT NULL REFERENCES branches(name), revision INTEGER NOT NULL
);
CREATE TABLE steps (
    branch TEXT NOT NULL REFERENCES branches(name), n INTEGER NOT NULL, changed INTEGER NOT NULL,
    summary TEXT NOT NULL, body TEXT NOT NULL, PRIMARY KEY (branch, n)
);
CREATE INDEX changed_steps ON steps(branch, n) WHERE changed = 1;
CREATE TABLE checkpoints (
    branch TEXT NOT NULL REFERENCES branches(name), n INTEGER NOT NULL,
    world TEXT NOT NULL, selection TEXT NOT NULL, PRIMARY KEY (branch, n)
);
CREATE TABLE attempts (branch TEXT NOT NULL REFERENCES branches(name), body TEXT NOT NULL);
CREATE INDEX branch_attempts ON attempts(branch);
CREATE TABLE receipts (id TEXT PRIMARY KEY, request TEXT NOT NULL, response TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS assets (id TEXT PRIMARY KEY, manifest TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS geometry_blobs (id TEXT PRIMARY KEY, body BLOB NOT NULL);
"""


def _dump(value):
    return json.dumps(value, separators=(",", ":"), allow_nan=False)


def _record_geometry(record):
    yield from record["initial_world"]["entities"]
    for step in record["steps"]:
        for change in step["changes"]:
            # Every predecessor already appears in the initial state or an earlier delta.
            yield change["after"]


class BranchStore:
    """One connection owned by a Session. Its lock serializes access from HTTP threads."""

    def __init__(self, path=None):
        try:
            self.db = sqlite3.connect(":memory:" if path is None else path, isolation_level=None,
                                      check_same_thread=False, timeout=0)
        except sqlite3.DatabaseError as exc:
            raise WorldError(f"cannot open AnGrid database: {exc}") from exc
        try:
            # SQLite releases this process-wide file lock on close or process exit.
            self.db.execute("PRAGMA locking_mode=EXCLUSIVE")
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.execute("PRAGMA trusted_schema=OFF")
            with self.atomic():
                application = self.db.execute("PRAGMA application_id").fetchone()[0]
                version = self.db.execute("PRAGMA user_version").fetchone()[0]
                if application == 0 and version == 0 and not self.db.execute(
                        "SELECT 1 FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' LIMIT 1").fetchone():
                    for statement in SCHEMA.strip().split(";"):
                        if statement.strip():
                            self.db.execute(statement)
                    self.db.execute(f"PRAGMA application_id={APPLICATION_ID}")
                    self.db.execute("PRAGMA user_version=1")
                elif (application, version) != (APPLICATION_ID, 1):
                    raise WorldError("unsupported AnGrid database format")
                else:
                    self.db.execute("CREATE TABLE IF NOT EXISTS assets (id TEXT PRIMARY KEY, manifest TEXT NOT NULL)")
                    self.db.execute("CREATE TABLE IF NOT EXISTS geometry_blobs (id TEXT PRIMARY KEY, body BLOB NOT NULL)")
                self.db.execute("""CREATE TABLE IF NOT EXISTS region_focus (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1), target TEXT NOT NULL)""")
                self.db.execute("""CREATE TABLE IF NOT EXISTS octree_parts (
                    id INTEGER PRIMARY KEY, asset_ref TEXT NOT NULL REFERENCES assets(id),
                    part_id TEXT NOT NULL, tree TEXT NOT NULL, UNIQUE(asset_ref, part_id))""")
                self.db.execute("""CREATE TABLE IF NOT EXISTS octree_nodes (
                    part INTEGER NOT NULL REFERENCES octree_parts(id), depth INTEGER NOT NULL,
                    morton INTEGER NOT NULL, state TEXT, child_mask INTEGER,
                    PRIMARY KEY(part, depth, morton)) WITHOUT ROWID""")
                self.db.execute("""CREATE TABLE IF NOT EXISTS document (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1), format_version INTEGER NOT NULL,
                    id TEXT NOT NULL, name TEXT NOT NULL)""")
        except BaseException as exc:
            self.db.close()
            if isinstance(exc, sqlite3.DatabaseError):
                raise WorldError(f"cannot open AnGrid database: {exc}") from exc
            raise

    @contextmanager
    def atomic(self):
        self.db.execute("BEGIN EXCLUSIVE")
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def close(self):
        self.db.close()

    def load_state(self):
        return self.db.execute("SELECT branch,revision FROM session WHERE singleton=1").fetchone()

    def set_state(self, branch, revision):
        self.db.execute("INSERT OR REPLACE INTO session VALUES (1,?,?)", (branch, revision))

    def region_focus(self):
        row = self.db.execute("SELECT target FROM region_focus WHERE singleton=1").fetchone()
        return json.loads(row[0]) if row else None

    def set_region_focus(self, target):
        if target is None:
            self.db.execute("DELETE FROM region_focus WHERE singleton=1")
        else:
            self.db.execute("INSERT OR REPLACE INTO region_focus VALUES (1,?)", (_dump(target),))

    def branches(self):
        return [row[0] for row in self.db.execute("SELECT name FROM branches ORDER BY rowid")]

    def head(self, branch):
        return self.db.execute("SELECT head FROM branches WHERE name=?", (branch,)).fetchone()[0]

    def tip(self, branch):
        return self.db.execute("SELECT tip FROM branches WHERE name=?", (branch,)).fetchone()[0]

    def set_head(self, branch, n):
        self.db.execute("UPDATE branches SET head=? WHERE name=?", (n, branch))

    def fork(self, parent, name, at):
        if not 0 <= at <= self.tip(parent):
            raise WorldError("fork step is outside the parent history")
        meta = {"record_format": 1, "branch": name, "parent_branch": parent, "fork_step": at}
        self.db.execute("INSERT INTO branches VALUES (?,?,?,?,?,?)", (name, parent, at, at, at, _dump(meta)))

    def _segments(self, branch, first, last):
        """Newest physical segments first. Ancestors own rows through each fork point."""
        while first <= last:
            parent, fork = self.db.execute("SELECT parent,fork FROM branches WHERE name=?", (branch,)).fetchone()
            start = max(first, fork + 1) if parent is not None else first
            if start <= last:
                yield branch, start, last
            if parent is None:
                return
            branch, last = parent, min(last, fork)

    def _rows(self, branch, first, last, column):
        for owner, lo, hi in reversed(list(self._segments(branch, first, last))):
            rows = self.db.execute(f"SELECT {column} FROM steps WHERE branch=? AND n BETWEEN ? AND ? ORDER BY n",
                                   (owner, lo, hi))
            for (body,) in rows:
                yield json.loads(body)

    def get_step(self, branch, n):
        return next(self._rows(branch, n, n, "body")) if n else None

    def page(self, branch, before_step, limit):
        return list(self._rows(branch, max(1, before_step - limit), before_step - 1, "summary"))

    def next_change(self, branch, head, undo):
        first, last = (1, head) if undo else (head + 1, self.tip(branch))
        segments = self._segments(branch, first, last)
        if not undo:
            segments = reversed(list(segments))
        order = "DESC" if undo else "ASC"
        for owner, lo, hi in segments:
            row = self.db.execute("SELECT summary FROM steps WHERE branch=? AND changed=1 AND n BETWEEN ? AND ? "
                                  f"ORDER BY n {order} LIMIT 1", (owner, lo, hi)).fetchone()
            if row:
                return json.loads(row[0])
        return None

    def append(self, branch, step, world, selection):
        from .history import _changed, _summary

        n = step["step"]
        cursor = self.db.execute("UPDATE branches SET head=?,tip=? WHERE name=? AND head=tip AND tip=?",
                                 (n, n, branch, n - 1))
        if cursor.rowcount != 1:
            raise WorldError("step must extend the branch tip")
        self.db.execute("INSERT INTO steps VALUES (?,?,?,?,?)",
                        (branch, n, _changed(step), _dump(_summary(step)), _dump(step)))
        if n % CHECKPOINT_INTERVAL == 0:
            self.db.execute("INSERT INTO checkpoints VALUES (?,?,?,?)", (branch, n, _dump(world), _dump(selection)))

    def snapshot(self, branch, step):
        from .history import _apply_step

        if not 0 <= step <= self.tip(branch):
            raise WorldError(f"step outside branch: {step}")
        checkpoint = step - step % CHECKPOINT_INTERVAL
        owner, _, _ = next(self._segments(branch, checkpoint, checkpoint))
        world, selection = self.db.execute("SELECT world,selection FROM checkpoints WHERE branch=? AND n=?",
                                           (owner, checkpoint)).fetchone()
        world, selection = json.loads(world), json.loads(selection)
        for i, saved in enumerate(self._rows(branch, checkpoint + 1, step, "body"), checkpoint + 1):
            world, selection = _apply_step(world, selection, saved, i)
        return world, selection

    def add_attempt(self, branch, step):
        self.db.execute("INSERT INTO attempts VALUES (?,?)", (branch, _dump(step)))

    def attempt_count(self, branch):
        return self.db.execute("SELECT count(*) FROM attempts WHERE branch=?", (branch,)).fetchone()[0]

    def get_receipt(self, call_id):
        row = self.db.execute("SELECT request,response FROM receipts WHERE id=?", (call_id,)).fetchone()
        return (row[0], json.loads(row[1])) if row is not None else None

    def put_receipt(self, call_id, key, response):
        self.db.execute("INSERT INTO receipts VALUES (?,?,?)", (call_id, key, _dump(response)))

    def put_asset(self, asset_ref, manifest):
        cursor = self.db.execute("INSERT OR IGNORE INTO assets VALUES (?,?)", (asset_ref, _dump(manifest)))
        if cursor.rowcount and manifest.get("kind") == "voxel_octree":
            self._index_octree(manifest)
        return cursor.rowcount == 1

    def _index_octree(self, manifest):
        for part in manifest["parts"]:
            tree = part["octree"]
            header = {key: tree[key] for key in ("origin_m", "max_depth", "root_size_m", "default_leaf_state")}
            cursor = self.db.execute("INSERT INTO octree_parts(asset_ref,part_id,tree) VALUES (?,?,?)",
                                     (manifest["asset_ref"], part["part_id"], _dump(header)))
            self.db.executemany("INSERT INTO octree_nodes VALUES (?,?,?,?,?)", (
                (cursor.lastrowid, node["depth"], node["morton"], node.get("state"), node.get("child_mask"))
                for node in tree["nodes"]
            ))

    def _ensure_octree_index(self, asset_ref):
        from .importers import validate_voxel_asset

        if not isinstance(asset_ref, str) or not asset_ref:
            raise WorldError("asset_ref must be a non-empty string")
        if self.db.execute("SELECT 1 FROM octree_parts WHERE asset_ref=? LIMIT 1", (asset_ref,)).fetchone():
            return
        # Databases saved before the node index keep the original manifests. Build the
        # index on the first local read. The savepoint also works inside an editing call.
        manifest = validate_voxel_asset(self.get_asset(asset_ref))
        self.db.execute("SAVEPOINT build_octree_index")
        try:
            self._index_octree(manifest)
        except BaseException:
            self.db.execute("ROLLBACK TO build_octree_index")
            raise
        finally:
            self.db.execute("RELEASE build_octree_index")

    def region_parts(self, asset_ref, part_id=None):
        self._ensure_octree_index(asset_ref)
        if part_id is None:
            rows = self.db.execute("SELECT part_id,tree FROM octree_parts WHERE asset_ref=? ORDER BY id", (asset_ref,))
        else:
            rows = self.db.execute("SELECT part_id,tree FROM octree_parts WHERE asset_ref=? AND part_id=?",
                                   (asset_ref, part_id))
        parts = []
        for name, raw in rows:
            tree = json.loads(raw)
            parts.append({"part_id": name, "max_depth": tree["max_depth"], "root_size_m": tree["root_size_m"]})
        return parts

    def read_octree_node(self, asset_ref, part_id, depth, morton):
        from .importers.gltf import resolve_octree_address

        if not isinstance(part_id, str) or not part_id:
            raise WorldError("part_id must be a non-empty string")
        self._ensure_octree_index(asset_ref)
        row = self.db.execute("SELECT id,tree FROM octree_parts WHERE asset_ref=? AND part_id=?",
                              (asset_ref, part_id)).fetchone()
        if row is None:
            raise WorldError(f"unknown geometry part_id: {part_id}")
        part, raw = row

        def lookup(address):
            node = self.db.execute("SELECT state,child_mask FROM octree_nodes WHERE part=? AND depth=? AND morton=?",
                                   (part, *address)).fetchone()
            if node is None:
                return None
            return {"state": node[0]} if node[0] is not None else {"child_mask": node[1]}

        return resolve_octree_address(asset_ref, part_id, json.loads(raw), lookup, depth, morton)

    def get_asset(self, asset_ref):
        if not isinstance(asset_ref, str) or not asset_ref:
            raise WorldError("asset_ref must be a non-empty string")
        row = self.db.execute("SELECT manifest FROM assets WHERE id=?", (asset_ref,)).fetchone()
        if row is None:
            raise WorldError(f"unknown asset_ref: {asset_ref}")
        return json.loads(row[0])

    def put_geometry_blob(self, blob_ref, body):
        self.db.execute("INSERT OR IGNORE INTO geometry_blobs VALUES (?,?)", (blob_ref, sqlite3.Binary(body)))

    def get_geometry_blob(self, blob_ref):
        row = self.db.execute("SELECT body FROM geometry_blobs WHERE id=?", (blob_ref,)).fetchone()
        if row is None:
            raise WorldError(f"unknown geometry source blob: {blob_ref}")
        return bytes(row[0])

    def import_record(self, record):
        from .history import _apply_step
        from .importers import validate_voxel_asset

        if type(record.get("record_format")) is not int or record["record_format"] != 1:
            raise WorldError("unsupported record format")
        branch = record.get("branch")
        if not isinstance(branch, str) or not branch:
            raise WorldError("expected a branch name")
        if not isinstance(record.get("attempts", []), list):
            raise WorldError("attempts must be an array")
        geometry_assets = record.get("geometry_assets", {})
        geometry_blobs = record.get("geometry_blobs", {})
        if not isinstance(geometry_assets, dict) or not isinstance(geometry_blobs, dict):
            raise WorldError("geometry_assets and geometry_blobs must be objects")
        for asset_ref, manifest in geometry_assets.items():
            validate_voxel_asset(manifest)
            if manifest["asset_ref"] != asset_ref:
                raise WorldError(f"geometry asset key differs from its reference: {asset_ref}")
        for blob_ref, encoded in geometry_blobs.items():
            if not isinstance(blob_ref, str) or not isinstance(encoded, str):
                raise WorldError("geometry blob keys and values must be strings")
            try:
                body = b64decode(encoded, validate=True)
            except (ValueError, TypeError) as exc:
                raise WorldError(f"invalid base64 geometry blob: {blob_ref}") from exc
            if blob_ref != "sha256:" + sha256(body).hexdigest():
                raise WorldError(f"geometry blob digest does not match: {blob_ref}")
            self.put_geometry_blob(blob_ref, body)
        for asset_ref, manifest in geometry_assets.items():
            source_ref = manifest.get("source_blob_ref")
            if (not isinstance(source_ref, str) or source_ref not in geometry_blobs
                    or source_ref != "sha256:" + str(manifest.get("source", {}).get("sha256"))):
                raise WorldError(f"missing source blob for geometry asset: {asset_ref}")
            self.put_asset(asset_ref, manifest)
        world, selection = record.get("initial_world"), []
        validate_world(world)
        meta = {key: value for key, value in record.items()
                if key not in ("initial_world", "steps", "attempts", "geometry_assets", "geometry_blobs")}
        # An imported branch archive becomes the root of its new store. Its former
        # ancestry is not a local parent branch and must not leak into the new root.
        meta["branch"] = branch
        meta.pop("parent_branch", None)
        meta.pop("fork_step", None)
        if "attempts" in record:
            meta["attempts"] = []
        self.db.execute("INSERT INTO branches VALUES (?,NULL,0,0,0,?)", (branch, _dump(meta)))
        self.db.execute("INSERT INTO checkpoints VALUES (?,0,?,?)", (branch, _dump(world), "[]"))
        for i, step in enumerate(record["steps"], 1):
            try:
                world, selection = _apply_step(world, selection, step, i)
                self.append(branch, step, world, selection)
            except (WorldError, KeyError, TypeError) as exc:
                raise WorldError(f"step {i}: {exc}") from exc
        for entity in _record_geometry(record):
            reference = entity.get("geometry_ref")
            if reference:
                if reference not in geometry_assets:
                    raise WorldError(f"missing geometry asset in archive: {reference}")
                if entity["local_bounds_m"] != geometry_assets[reference].get("voxel_bounds_m"):
                    raise WorldError(f"{entity['id']}: bounds differ from the referenced asset")
        for attempt in record.get("attempts", []):
            self.add_attempt(branch, attempt)

    def export_record(self, branch):
        meta, = self.db.execute("SELECT metadata FROM branches WHERE name=?", (branch,)).fetchone()
        record = json.loads(meta)
        record["initial_world"] = self.snapshot(branch, 0)[0]
        record["steps"] = list(self._rows(branch, 1, self.tip(branch), "body"))
        attempts = [json.loads(body) for (body,) in self.db.execute(
            "SELECT body FROM attempts WHERE branch=? ORDER BY rowid", (branch,))]
        if attempts:
            record["attempts"] = attempts
        references = {entity["geometry_ref"] for entity in _record_geometry(record) if entity.get("geometry_ref")}
        if references:
            assets = {}
            blobs = {}
            for reference in sorted(references):
                manifest = self.get_asset(reference)
                assets[reference] = manifest
                source_ref = manifest.get("source_blob_ref")
                if source_ref and source_ref not in blobs:
                    blobs[source_ref] = b64encode(self.get_geometry_blob(source_ref)).decode("ascii")
            record["geometry_assets"] = assets
            record["geometry_blobs"] = blobs
        return record
