"""SQLite storage for branch-local steps, shared history prefixes and replay checkpoints."""

from contextlib import contextmanager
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
"""


def _dump(value):
    return json.dumps(value, separators=(",", ":"), allow_nan=False)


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
        return cursor.rowcount == 1

    def get_asset(self, asset_ref):
        row = self.db.execute("SELECT manifest FROM assets WHERE id=?", (asset_ref,)).fetchone()
        if row is None:
            raise WorldError(f"unknown asset_ref: {asset_ref}")
        return json.loads(row[0])

    def import_record(self, record):
        from .history import _apply_step

        if type(record.get("record_format")) is not int or record["record_format"] != 1:
            raise WorldError("unsupported record format")
        branch = record.get("branch")
        if not isinstance(branch, str) or not branch:
            raise WorldError("expected a branch name")
        if not isinstance(record.get("attempts", []), list):
            raise WorldError("attempts must be an array")
        world, selection = record.get("initial_world"), []
        validate_world(world)
        meta = {key: value for key, value in record.items() if key not in ("initial_world", "steps", "attempts")}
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
        return record
