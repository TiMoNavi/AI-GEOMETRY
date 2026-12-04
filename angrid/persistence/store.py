"""SQLite storage for branch-local steps, shared history prefixes and replay checkpoints."""

from collections import OrderedDict
from concurrent.futures import Future
from contextlib import closing, contextmanager
from base64 import b64decode, b64encode
from bisect import bisect_right
from hashlib import sha256
from functools import lru_cache
import json
import sqlite3
from threading import RLock

from ..geometry.assets.adaptive import IndexedAsset
from ..geometry.assets.volume import MAX_VOLUME_PAGE_NODES, material_cell_counts, root_volume_summary
from ..geometry.assets.boundary_blocks import decode_page, encode_boundary_blocks, expand_boundary_blocks, page_node
from ..geometry.assets.brick_pages import brick_layout, brick_node, decode_brick_page, reserved_brick_roots
from ..geometry.assets.planar_blocks import block_node, encode_tree, expand_tree
from ..geometry.queries.geometry_inspection import inventory_header, inventory_page_header, part_inventory
from .records import apply_step, step_changed, step_summary
from .surface_faces import read_faces, write_faces
from ..geometry.assets.voxel_assets import MAX_OCTREE_DEPTH, is_cell_derived_asset, resolve_octree_address, validate_voxel_asset
from ..core.errors import SurfaceIndexUnavailable, WorldError
from ..core.geometry_reads import current_geometry_reads
from .project_data import create_tables as create_project_tables
from ..core.world import validate_world


CHECKPOINT_INTERVAL = 32
APPLICATION_ID = 0x41475244  # AGRD
BRICK_DB_VERSION = 3  # Version 2 used full brick pages, version 3 also permits specialized block indexes.
# Bound cold preparation work and the number of packed trees kept per open store.
SURFACE_BVH_MAX_FACES = 65_536
SECTION_BVH_MAX_BUILD_FACES = 2048
SURFACE_BVH_CACHE_PARTS = 8
# At a fixed depth, 64 aligned Morton keys cover a 4 x 4 x 4 block.
MATERIAL_PAGE_SIZE = 64
# Long face lists can retain many Python integers for a single admission.
SURFACE_LEAF_MAX_JSON_BYTES = 128
SURFACE_LEAF_CACHE_SIZE = 128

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


def _decode_surface_leaf(part, state, encoded):
    # The part key scopes the face IDs. Addresses stay in the ordinary node cache.
    return state, tuple(json.loads(encoded))


def _encode_part_tree(part):
    tree = part["octree"]
    if "planar_blocks" in tree or "boundary_blocks" in tree:
        return tree  # Keep the block choices recorded by the original writer.
    tree = encode_tree(tree)
    if "radial_bounds" in part:
        return encode_boundary_blocks(tree)
    return tree


def _encode_asset(manifest):
    if manifest.get("kind") != "voxel_octree":
        return manifest
    return {**manifest, "parts": [{**part, "octree": _encode_part_tree(part)} for part in manifest["parts"]]}


def _logical_asset(asset):
    if asset.get("kind") != "voxel_octree":
        return asset
    parts = [{**p, "octree": expand_tree(expand_boundary_blocks(p["octree"]))} for p in asset["parts"]]
    reads = current_geometry_reads.get()
    if reads is not None:
        reads.manifest_node_records_loaded += sum(len(p["octree"]["nodes"]) for p in parts)
    return {**asset, "parts": parts}


def _record_geometry(record):
    yield from record["initial_world"]["entities"]
    for step in record["steps"]:
        for change in step["changes"]:
            # Every predecessor already appears in the initial state or an earlier delta.
            yield change["after"]


class BranchStore:
    """One connection owned by a Session. Its lock serializes access from HTTP threads."""

    def __init__(self, path=None):
        self._cached_node = lru_cache(maxsize=32768)(self._indexed_node)
        self._surface_leaf = lru_cache(maxsize=SURFACE_LEAF_CACHE_SIZE)(_decode_surface_leaf)
        self._material_pages = OrderedDict()
        self._block_ranges = lru_cache(maxsize=32)(self._read_block_ranges)
        self._block_profile = lru_cache(maxsize=256)(self._read_block_profile)
        self._brick_page = lru_cache(maxsize=256)(self._read_brick_page)
        self._surface_bvhs = OrderedDict()
        self._first_section_planes = OrderedDict()
        self._index_lock = RLock()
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
                elif application != APPLICATION_ID or version not in (1, 2, BRICK_DB_VERSION):
                    raise WorldError("unsupported AnGrid database format")
                else:
                    self.db.execute("CREATE TABLE IF NOT EXISTS assets (id TEXT PRIMARY KEY, manifest TEXT NOT NULL)")
                    self.db.execute("CREATE TABLE IF NOT EXISTS geometry_blobs (id TEXT PRIMARY KEY, body BLOB NOT NULL)")
                create_project_tables(self.db)
                self.db.execute("""CREATE TABLE IF NOT EXISTS region_focus (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1), target TEXT NOT NULL)""")
                self.db.execute("""CREATE TABLE IF NOT EXISTS project_findings (
                    branch TEXT NOT NULL REFERENCES branches(name), step INTEGER NOT NULL,
                    id TEXT NOT NULL, body TEXT NOT NULL, PRIMARY KEY(branch, step, id))""")
                self.db.execute("""CREATE TABLE IF NOT EXISTS octree_parts (
                    id INTEGER PRIMARY KEY, asset_ref TEXT NOT NULL REFERENCES assets(id),
                    part_id TEXT NOT NULL, tree TEXT NOT NULL, UNIQUE(asset_ref, part_id))""")
                self.db.execute("""CREATE TABLE IF NOT EXISTS octree_nodes (
                    part INTEGER NOT NULL REFERENCES octree_parts(id), depth INTEGER NOT NULL,
                    morton INTEGER NOT NULL, state TEXT, child_mask INTEGER,
                    PRIMARY KEY(part, depth, morton)) WITHOUT ROWID""")
                self.db.execute("""CREATE TABLE IF NOT EXISTS octree_planar_blocks (
                    part INTEGER NOT NULL REFERENCES octree_parts(id) ON DELETE CASCADE,
                    depth INTEGER NOT NULL, morton INTEGER NOT NULL, body TEXT NOT NULL,
                    PRIMARY KEY(part, depth, morton)) WITHOUT ROWID""")
                self.db.execute("""CREATE TABLE IF NOT EXISTS octree_boundary_blocks (
                    part INTEGER NOT NULL REFERENCES octree_parts(id) ON DELETE CASCADE,
                    depth INTEGER NOT NULL, morton INTEGER NOT NULL, body TEXT NOT NULL,
                    PRIMARY KEY(part, depth, morton)) WITHOUT ROWID""")
                self.db.execute("""CREATE TABLE IF NOT EXISTS octree_surface_refs (
                    part INTEGER NOT NULL REFERENCES octree_parts(id), depth INTEGER NOT NULL,
                    morton INTEGER NOT NULL, face_ids TEXT NOT NULL,
                    PRIMARY KEY(part, depth, morton)) WITHOUT ROWID""")
                self.db.execute("""CREATE TABLE IF NOT EXISTS octree_query_assets (
                    asset_ref TEXT PRIMARY KEY REFERENCES assets(id) ON DELETE CASCADE, metadata TEXT NOT NULL)""")
                self.db.execute("""CREATE TABLE IF NOT EXISTS octree_brick_layouts (
                    part INTEGER PRIMARY KEY REFERENCES octree_parts(id) ON DELETE CASCADE,
                    version INTEGER NOT NULL CHECK(version=1), root_depth INTEGER NOT NULL)""")
                self.db.execute("""CREATE TABLE IF NOT EXISTS octree_brick_pages (
                    part INTEGER NOT NULL REFERENCES octree_parts(id) ON DELETE CASCADE,
                    morton INTEGER NOT NULL, payload BLOB NOT NULL, PRIMARY KEY(part,morton)) WITHOUT ROWID""")
                self.db.execute("""CREATE TABLE IF NOT EXISTS octree_query_parts (
                    part INTEGER PRIMARY KEY REFERENCES octree_parts(id) ON DELETE CASCADE, metadata TEXT NOT NULL)""")
                self.db.execute("""CREATE TABLE IF NOT EXISTS surface_face_sets (
                    part INTEGER PRIMARY KEY REFERENCES octree_parts(id) ON DELETE CASCADE,
                    face_count INTEGER NOT NULL CHECK(face_count > 0))""")
                self.db.execute("""CREATE TABLE IF NOT EXISTS surface_faces (
                    part INTEGER NOT NULL REFERENCES surface_face_sets(part) ON DELETE CASCADE,
                    face_id INTEGER NOT NULL CHECK(face_id >= 0), vertices BLOB NOT NULL CHECK(length(vertices)=72),
                    PRIMARY KEY(part, face_id)) WITHOUT ROWID""")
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
        with self._index_lock:
            self.db.execute("BEGIN EXCLUSIVE")
            try:
                yield
                self.db.commit()
            except BaseException:
                self.db.rollback()
                self._clear_geometry_cache()
                raise

    @contextmanager
    def _index_savepoint(self):
        # A registration or archive repair can run alone or within a session transaction.
        with self._index_lock:
            self.db.execute("SAVEPOINT publish_geometry")
            try:
                yield
            except BaseException:
                self.db.execute("ROLLBACK TO publish_geometry")
                self._clear_geometry_cache()
                raise
            finally:
                self.db.execute("RELEASE publish_geometry")

    def _clear_geometry_cache(self):
        self._cached_node.cache_clear()
        self._surface_leaf.cache_clear()
        self._material_pages.clear()
        self._block_ranges.cache_clear()
        self._block_profile.cache_clear()
        self._brick_page.cache_clear()
        self._surface_bvhs.clear()
        self._first_section_planes.clear()

    def close(self):
        self._clear_geometry_cache()
        self.db.close()

    def backup_to(self, path):
        with closing(sqlite3.connect(path)) as destination:
            self.db.backup(destination)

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

    def iter_steps(self, branch):
        """Yield this branch's full logical history, including inherited steps."""
        return self._rows(branch, 1, self.tip(branch), "body")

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

        n = step["step"]
        cursor = self.db.execute("UPDATE branches SET head=?,tip=? WHERE name=? AND head=tip AND tip=?",
                                 (n, n, branch, n - 1))
        if cursor.rowcount != 1:
            raise WorldError("step must extend the branch tip")
        self.db.execute("INSERT INTO steps VALUES (?,?,?,?,?)",
                        (branch, n, step_changed(step), _dump(step_summary(step)), _dump(step)))
        if n % CHECKPOINT_INTERVAL == 0:
            self.db.execute("INSERT INTO checkpoints VALUES (?,?,?,?)", (branch, n, _dump(world), _dump(selection)))

    def snapshot(self, branch, step):

        if not 0 <= step <= self.tip(branch):
            raise WorldError(f"step outside branch: {step}")
        checkpoint = step - step % CHECKPOINT_INTERVAL
        owner, _, _ = next(self._segments(branch, checkpoint, checkpoint))
        world, selection = self.db.execute("SELECT world,selection FROM checkpoints WHERE branch=? AND n=?",
                                           (owner, checkpoint)).fetchone()
        world, selection = json.loads(world), json.loads(selection)
        for i, saved in enumerate(self._rows(branch, checkpoint + 1, step, "body"), checkpoint + 1):
            world, selection = apply_step(world, selection, saved, i)
        return world, selection

    def add_attempt(self, branch, step):
        self.db.execute("INSERT INTO attempts VALUES (?,?)", (branch, _dump(step)))

    def attempt_count(self, branch):
        return self.db.execute("SELECT count(*) FROM attempts WHERE branch=?", (branch,)).fetchone()[0]

    def get_receipt(self, call_id):
        row = self.db.execute("SELECT request,response FROM receipts WHERE id=?", (call_id,)).fetchone()
        return (row[0], json.loads(row[1])) if row is not None else None

    def findings(self, position=None):
        if position is None:
            rows = self.db.execute("SELECT body FROM project_findings ORDER BY rowid DESC")
        else:
            rows = self.db.execute(
                "SELECT body FROM project_findings WHERE branch=? AND step=? ORDER BY rowid DESC", position)
        return [json.loads(row[0]) for row in rows]

    def put_finding(self, finding):
        body = json.dumps(finding, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        if len(body.encode("utf-8")) > 512 * 1024:
            raise WorldError("finding exceeds 512 KiB")
        self.db.execute("INSERT OR REPLACE INTO project_findings(branch,step,id,body) VALUES(?,?,?,?)",
                        (finding["branch"], finding["step"], finding["id"], body))

    def put_receipt(self, call_id, key, response):
        self.db.execute("INSERT INTO receipts VALUES (?,?,?)", (call_id, key, _dump(response)))

    def put_asset(self, asset_ref, manifest, *, surface_faces=None):
        with self._index_savepoint():
            inserted = self.db.execute("SELECT 1 FROM assets WHERE id=?", (asset_ref,)).fetchone() is None
            if inserted:
                physical = _encode_asset(manifest)
                self.db.execute("INSERT INTO assets VALUES (?,?)", (asset_ref, _dump(physical)))
            if manifest.get("kind") == "voxel_octree":
                if inserted:
                    self._index_octree(manifest, physical)
                if inserted or surface_faces is not None:
                    source_format = manifest.get("source", {}).get("format")
                    blob = manifest.get("source_blob_ref")
                    if surface_faces is not None or source_format == "angrid_native" or (
                        source_format == "glTF 2.0 binary" and blob
                        and self.db.execute("SELECT 1 FROM geometry_blobs WHERE id=?", (blob,)).fetchone()
                        and not is_cell_derived_asset(manifest)
                    ):
                        self._build_surface_face_index(manifest, surface_faces)
            return inserted

    def put_geometry_group(self, entries):
        """Publish edited blobs, manifests and complete face indexes as one operation."""
        with self._index_savepoint():
            for manifest, blob, faces in entries:
                self.put_geometry_blob(manifest["source_blob_ref"], blob)
                self.put_asset(manifest["asset_ref"], manifest, surface_faces=faces)

    def put_asset_group(self, entries):
        """Publish related manifests and their triangle indexes together."""
        with self._index_savepoint():
            for manifest, surface_faces in entries:
                self.put_asset(manifest["asset_ref"], manifest, surface_faces=surface_faces)

    def _build_surface_face_index(self, manifest, triangles=None):
        from ..geometry.assets.source_mesh import load_source_part_meshes

        rows = self.db.execute("""SELECT p.part_id,p.id,s.face_count,
            (SELECT count(*) FROM surface_faces f WHERE f.part=p.id)
            FROM octree_parts p LEFT JOIN surface_face_sets s ON s.part=p.id WHERE p.asset_ref=?""",
                               (manifest["asset_ref"],))
        indexed = {name: (key, published, stored) for name, key, published, stored in rows}
        pending = [part for part in manifest["parts"]
                   if indexed[part["part_id"]][1:] != (part["triangle_count"], part["triangle_count"])]
        if not pending:
            return False
        if triangles is None:
            source = manifest["source"]
            if source.get("format") != "angrid_native" and manifest.get("source_blob_ref") != (
                    "sha256:" + str(source.get("sha256"))):
                raise WorldError("surface index source reference differs from the recorded digest")
            blob = b"" if source.get("format") == "angrid_native" else self.surface_bytes(manifest)
            meshes = load_source_part_meshes(blob, manifest, pending)
            data = (mesh.vertices[mesh.faces] for mesh in meshes)
        else:
            if any(part["part_id"] not in triangles for part in pending):
                raise WorldError("surface index does not include every requested part")
            data = (triangles[part["part_id"]] for part in pending)
        for part, faces in zip(pending, data, strict=True):
            write_faces(self.db, indexed[part["part_id"]][0], part["triangle_count"], faces)
            self._surface_bvhs.pop((manifest["asset_ref"], part["part_id"]), None)
            self._first_section_planes.pop((manifest["asset_ref"], part["part_id"]), None)
        return True

    def ensure_surface_face_index(self, asset_ref):
        """Explicitly recover an older project from its immutable, hash-verified source."""
        with self._index_savepoint():
            self._ensure_octree_index(asset_ref)
            manifest = self.get_asset(asset_ref)
            source_format = manifest.get("source", {}).get("format")
            if source_format != "angrid_native" and (
                    source_format != "glTF 2.0 binary" or not manifest.get("source_blob_ref")):
                raise SurfaceIndexUnavailable("geometry has no archived surface source")
            if is_cell_derived_asset(manifest):
                raise SurfaceIndexUnavailable("cell-derived geometry has no source surface")
            validate_voxel_asset(manifest)
            if self.db.execute("SELECT 1 FROM octree_query_assets WHERE asset_ref=?", (asset_ref,)).fetchone() is None:
                self._index_query_metadata(manifest)
            return self._build_surface_face_index(manifest)

    def indexed_surface_faces(self, asset_ref, part_id, face_ids=None, *, rebuild=False):
        """Return normalized triangles in requested order. Strict reads never open source bytes."""
        with self._index_lock:
            if rebuild:
                self.ensure_surface_face_index(asset_ref)
            row = self.db.execute("""SELECT p.id,q.metadata FROM octree_parts p
                JOIN octree_query_parts q ON q.part=p.id WHERE p.asset_ref=? AND p.part_id=?""",
                                  (asset_ref, part_id)).fetchone()
            if row is None:
                raise SurfaceIndexUnavailable(f"no indexed geometry for part: {part_id}")
            return read_faces(self.db, row[0], json.loads(row[1]).get("triangle_count", 0), face_ids)

    def _index_octree(self, manifest, physical):
        for part in physical["parts"]:
            tree = part["octree"]
            header = {key: tree[key] for key in ("origin_m", "max_depth", "root_size_m", "default_leaf_state")}
            cursor = self.db.execute("INSERT INTO octree_parts(asset_ref,part_id,tree) VALUES (?,?,?)",
                                     (manifest["asset_ref"], part["part_id"], _dump(header)))
            self._write_part_nodes(cursor.lastrowid, tree)
        self._index_query_metadata(manifest)

    def _write_part_nodes(self, part, tree):
        cut, rows, pages = brick_layout(tree)
        # An interrupted legacy repair can leave rows for a subsequently reused part id.
        for table in ("octree_nodes", "octree_surface_refs", "octree_brick_pages", "octree_brick_layouts",
                      "octree_planar_blocks", "octree_boundary_blocks"):
            self.db.execute(f"DELETE FROM {table} WHERE part=?", (part,))
        for field in ("planar_blocks", "boundary_blocks"):
            self.db.executemany(f"INSERT INTO octree_{field} VALUES (?,?,?,?)", (
                (part, b["depth"], b["morton"], _dump(b)) for b in tree.get(field, ())))
        self.db.executemany("INSERT INTO octree_nodes VALUES (?,?,?,?,?)", (
            (part, n["depth"], n["morton"], n.get("state"), n.get("child_mask")) for n in rows))
        self.db.executemany("INSERT INTO octree_surface_refs VALUES (?,?,?,?)", (
            (part, n["depth"], n["morton"], _dump(n["surface_refs"])) for n in rows if "surface_refs" in n))
        written = self.db.executemany("INSERT INTO octree_brick_pages VALUES (?,?,?)", (
            (part, code, payload) for _, code, payload in pages))
        self.db.execute("INSERT INTO octree_brick_layouts VALUES (?,1,?)", (part, cut))
        self.db.execute(f"PRAGMA user_version={BRICK_DB_VERSION}")
        reads = current_geometry_reads.get()
        if reads is not None:
            reads.stored_octree_node_rows += len(rows)
            reads.stored_brick_pages += written.rowcount
            reads.stored_planar_blocks += len(tree.get("planar_blocks", ()))
            reads.stored_boundary_blocks += len(tree.get("boundary_blocks", ()))

    def _ensure_brick_layouts(self, asset_ref):
        with self._index_lock:
            pending = dict(self.db.execute("""SELECT p.part_id,p.id FROM octree_parts p
                LEFT JOIN octree_brick_layouts b ON b.part=p.id WHERE p.asset_ref=? AND b.part IS NULL""",
                                           (asset_ref,)))
            if not pending:
                return
            with self._index_savepoint():
                # Rebuild derived indexes from the immutable manifest, including virtual block nodes.
                physical = self._stored_asset(asset_ref)
                manifest = _logical_asset(physical)
                for part in physical["parts"]:
                    if part["part_id"] in pending:
                        self._write_part_nodes(pending[part["part_id"]], _encode_part_tree(part))
                self._index_query_metadata(manifest)
                self._clear_geometry_cache()

    def _index_query_metadata(self, manifest):
        # Compute evidence coverage once, when the complete manifest is already in memory.
        header = {key: manifest[key] for key in
                  ("asset_ref", "kind", "voxel_size_m", "source", "source_blob_ref") if key in manifest}
        header["inventory"] = inventory_header(manifest)
        ids = dict(self.db.execute("SELECT part_id,id FROM octree_parts WHERE asset_ref=?",
                                   (manifest["asset_ref"],)))
        for part in manifest["parts"]:
            tree = part["octree"]
            summary = {key: value for key, value in part.items() if key != "octree"}
            summary["inventory"] = part_inventory(manifest, part)
            summary["octree"] = {key: value for key, value in tree.items() if key != "nodes"}
            summary["indexed_surface_face_count"] = len({
                face for node in tree["nodes"] for face in node.get("surface_refs", ())
            })
            summary["indexed_occupied_leaf_count"] = sum(
                node.get("state") in ("solid", "boundary") for node in tree["nodes"]
            )
            summary["indexed_unknown_leaf_count"] = sum(
                node.get("state") == "unknown" for node in tree["nodes"]
            )
            counts = material_cell_counts(tree)
            if counts is not None:
                summary["indexed_material_cell_counts"] = counts
            if len(tree["nodes"]) <= MAX_VOLUME_PAGE_NODES:
                summary["indexed_root_volume"] = root_volume_summary(tree)
            self.db.execute("INSERT OR REPLACE INTO octree_query_parts VALUES (?,?)",
                            (ids[part["part_id"]], _dump(summary)))
        self.db.execute("INSERT OR REPLACE INTO octree_query_assets VALUES (?,?)",
                        (manifest["asset_ref"], _dump(header)))

    def inventory_page(self, asset_ref, offset, limit):
        if not isinstance(asset_ref, str) or not asset_ref.strip():
            raise WorldError("asset_ref must be a non-empty string")
        row = self.db.execute("SELECT json_extract(metadata, '$.inventory') FROM octree_query_assets "
                              "WHERE asset_ref=?", (asset_ref,)).fetchone()
        if row is None or row[0] is None:
            # Publish the missing summaries once for old stores. Future pages and
            # reopened sessions read the same small records as newly imported assets.
            with self._index_savepoint():
                self._ensure_octree_index(asset_ref)
                row = self.db.execute("SELECT json_extract(metadata, '$.inventory') FROM octree_query_assets "
                                      "WHERE asset_ref=?", (asset_ref,)).fetchone()
                if row is None or row[0] is None:
                    self._index_query_metadata(self.get_asset(asset_ref))
                    row = self.db.execute("SELECT json_extract(metadata, '$.inventory') FROM octree_query_assets "
                                          "WHERE asset_ref=?", (asset_ref,)).fetchone()
        header = inventory_page_header(json.loads(row[0]), offset, limit)
        # Older databases cached the inventory without grid descriptors. Project just the
        # descriptors from the stored part header without loading its cell blocks in Python.
        rows = self.db.execute("""SELECT json_extract(q.metadata, '$.inventory'),
            CASE WHEN json_type(q.metadata, '$.inventory.projection_grids') IS NULL THEN
                (SELECT json_group_array(json_object('axis', json_extract(g.value,'$.axis'),
                    'kind', json_extract(g.value,'$.kind'), 'pitch_m', json_extract(g.value,'$.pitch_m')))
                 FROM json_each(q.metadata, '$.projection_grids') AS g) END
            FROM octree_parts p JOIN octree_query_parts q ON q.part=p.id
            WHERE p.asset_ref=? ORDER BY p.id LIMIT ? OFFSET ?""", (asset_ref, limit, offset))
        parts = []
        for inventory, legacy_grids in rows:
            part = json.loads(inventory)
            if legacy_grids is not None:
                part["projection_grids"] = json.loads(legacy_grids)
            parts.append(part)
        return {**header, "parts": parts}

    def part_location_box(self, asset_ref, part_id, entity_bounds):
        """Locate a part using only small persisted index headers and its instance envelope."""
        row = self.db.execute("""SELECT p.tree, json_extract(q.metadata, '$.inventory.occupied_representation_bounds_m'),
            json_extract(q.metadata, '$.indexed_unknown_leaf_count') FROM octree_parts p
            LEFT JOIN octree_query_parts q ON q.part=p.id WHERE p.asset_ref=? AND p.part_id=?""",
                              (asset_ref, part_id)).fetchone()
        if row is None:
            if self.db.execute("SELECT 1 FROM octree_parts WHERE asset_ref=? LIMIT 1", (asset_ref,)).fetchone():
                raise WorldError(f"unknown geometry part_id: {part_id}")
            # Pre-index documents retain their entity envelope. Avoid constructing the
            # octree index simply to plan an observation, or presenting an unverified part.
            return entity_bounds, "legacy_entity_envelope", False
        tree = json.loads(row[0])
        if tree.get("default_leaf_state") == "empty" and row[1] is not None and row[2] == 0:
            return json.loads(row[1]), "stored_occupied_voxel_envelope", True
        origin = tree["origin_m"]
        size = tree["root_size_m"]
        # Both the part root and the entity's recorded voxel bounds enclose this
        # part. The intersection can be much tighter than the padded cubic root.
        box = {"min": [max(a, b) for a, b in zip(origin, entity_bounds["min"])],
               "max": [min(a + size, b) for a, b in zip(origin, entity_bounds["max"])]}
        return box, "part_root_within_entity_voxel_envelope", True

    def _read_block_ranges(self, part):
        # Disjoint Morton prefixes become disjoint intervals at the maximum depth.
        reads = current_geometry_reads.get()
        if reads is not None:
            reads.planar_block_directory_db_reads += 1
        rows = self.db.execute("""SELECT root_depth,NULL,NULL FROM octree_brick_layouts WHERE part=?
                                  UNION ALL SELECT depth,morton,0 FROM octree_planar_blocks WHERE part=?
                                  UNION ALL SELECT depth,morton,1 FROM octree_boundary_blocks WHERE part=?""",
                               (part, part, part))
        ranges = []
        cut = -1
        for depth, code, boundary in rows:
            if code is None:
                cut = depth
            else:
                ranges.append((code << (3 * (MAX_OCTREE_DEPTH - depth)), depth, code, boundary))
        ranges.sort()
        reserved = reserved_brick_roots(cut, ((d, m) for _, d, m, _ in ranges)) if cut >= 0 else set()
        return [item[0] for item in ranges], ranges, cut, reserved

    def _read_brick_page(self, part, morton):
        row = self.db.execute("SELECT payload FROM octree_brick_pages WHERE part=? AND morton=?",
                              (part, morton)).fetchone()
        reads = current_geometry_reads.get()
        if reads is not None:
            reads.indexed_node_db_reads += 1
            reads.brick_page_reads += 1
        return decode_brick_page(row[0]) if row else None

    def _read_block_profile(self, part, depth, morton, boundary):
        reads = current_geometry_reads.get()
        if boundary:
            row = self.db.execute("SELECT body FROM octree_boundary_blocks WHERE part=? AND depth=? AND morton=?",
                                  (part, depth, morton)).fetchone()
            if reads is not None:
                reads.boundary_block_page_reads += 1
            return decode_page(json.loads(row[0])["data"])
        if reads is not None:
            reads.planar_block_profile_db_reads += 1
        row = self.db.execute("SELECT body FROM octree_planar_blocks WHERE part=? AND depth=? AND morton=?",
                              (part, depth, morton)).fetchone()
        return json.loads(row[0])

    def _read_material_page(self, part, depth, start):
        slots = [None] * MATERIAL_PAGE_SIZE
        rows = self.db.execute("""SELECT morton,state,child_mask FROM octree_nodes
            WHERE part=? AND depth=? AND morton>=? AND morton<?""",
                               (part, depth, start, start + MATERIAL_PAGE_SIZE))
        count = 0
        for key, state, mask in rows:
            slots[key - start] = mask if state is None else state
            count += 1
        reads = current_geometry_reads.get()
        if reads is not None:
            reads.indexed_node_db_reads += 1
            reads.material_page_reads += 1
            reads.material_page_rows += count
        return tuple(slots)

    def _local_material_page(self, part, depth, morton):
        start = morton - morton % MATERIAL_PAGE_SIZE
        key = (part, depth, start)
        with self._index_lock:
            entry = self._material_pages.get(key)
            if entry is None:
                # A lone address in a sparse query only needs the point lookup below.
                self._material_pages[key] = morton
                if len(self._material_pages) > 512:
                    self._material_pages.popitem(last=False)
                return None
            self._material_pages.move_to_end(key)
            if isinstance(entry, int):
                if entry == morton:
                    return None
                entry = self._read_material_page(part, depth, start)
                self._material_pages[key] = entry
            return entry

    def _indexed_node(self, part, depth, morton, include_surface, material_pages=False):
        # Only immutable, committed assets are queried. Include the lookup mode in the
        # cache key so an occupancy-only read never needs the triangle reference list.
        reads = current_geometry_reads.get()
        starts, ranges, cut, reserved = self._block_ranges(part)
        if starts:
            pos = bisect_right(starts, morton << (3 * (MAX_OCTREE_DEPTH - depth))) - 1
            if pos >= 0:
                _, root_depth, root_code, boundary = ranges[pos]
                if depth >= root_depth and morton >> (3 * (depth - root_depth)) == root_code:
                    if boundary and depth > root_depth:
                        page = self._block_profile(part, root_depth, root_code, boundary)
                        if reads is not None:
                            reads.boundary_block_node_reads += 1
                        return page_node(page, depth - root_depth, morton, include_surface)
                    if not boundary:
                        block = self._block_profile(part, root_depth, root_code, boundary)
                        node = block_node(block, depth, morton, include_surface=include_surface)
                        if reads is not None:
                            reads.planar_block_node_reads += 1
                        return {k: v for k, v in node.items() if k not in ("depth", "morton")} if node else None
        if 0 <= cut < depth:
            levels = depth - cut
            root = morton >> (3 * levels)
            if root not in reserved:
                if reads is not None:
                    reads.brick_node_lookups += 1
                page = self._brick_page(part, root)
                node = brick_node(page, levels, morton, include_surface) if page is not None else None
                if node and "surface_refs" in node:
                    return node["state"], tuple(node["surface_refs"])
                return node
        if material_pages and not include_surface and depth:
            page = self._local_material_page(part, depth, morton)
            if page is not None:
                value = page[morton % MATERIAL_PAGE_SIZE]
                if value is None:
                    return None
                return {"child_mask": value} if isinstance(value, int) else {"state": value}
        if reads is not None:
            reads.indexed_node_db_reads += 1
        if include_surface:
            row = self.db.execute(
                """SELECT n.state,n.child_mask,r.face_ids FROM octree_nodes n
                   LEFT JOIN octree_surface_refs r USING(part,depth,morton)
                   WHERE n.part=? AND n.depth=? AND n.morton=?""", (part, depth, morton)
            ).fetchone()
        else:
            row = self.db.execute("SELECT state,child_mask,NULL FROM octree_nodes "
                                  "WHERE part=? AND depth=? AND morton=?",
                                  (part, depth, morton)).fetchone()
        if row is None:
            return None
        if row[2] is not None and len(row[2]) <= SURFACE_LEAF_MAX_JSON_BYTES and row[0] is not None:
            return self._surface_leaf(part, row[0], row[2])
        result = {"state": row[0]} if row[0] is not None else {"child_mask": row[1]}
        if row[2] is not None:
            result["surface_refs"] = json.loads(row[2])
        return result

    def _node_for_reader(self, part, depth, morton, include_surface):
        node = self._cached_node(part, depth, morton, include_surface)
        if isinstance(node, tuple):
            state, refs = node
            return {"state": state, "surface_refs": list(refs)}
        return node

    def indexed_asset(self, asset_ref, lock, *, part_ids=None, include_surface=False, material_pages=False):
        """Capture immutable headers. Deferred workers lock only for indexed I/O."""
        self._ensure_octree_index(asset_ref)
        self._ensure_brick_layouts(asset_ref)
        asset_sql = "SELECT metadata FROM octree_query_assets WHERE asset_ref=?"
        row = self.db.execute(asset_sql, (asset_ref,)).fetchone()
        sql = ("SELECT p.part_id,p.id,q.metadata FROM octree_parts p LEFT JOIN octree_query_parts q "
               "ON p.id=q.part WHERE p.asset_ref=?")
        params = [asset_ref]
        if part_ids is not None:
            names = sorted(set(part_ids))
            sql += " AND p.part_id IN (" + ",".join("?" for _ in names) + ")"
            params.extend(names)
        def part_headers():
            return [(name, key, json.loads(raw) if raw is not None else {})
                    for name, key, raw in self.db.execute(sql + " ORDER BY p.id", params)]

        headers = part_headers()
        if row is None or any("indexed_unknown_leaf_count" not in h for _, _, h in headers):
            # Historical query summaries can be missing. Physical rows no longer cover all logical leaves.
            with self._index_savepoint():
                self._index_query_metadata(self.get_asset(asset_ref))
            headers = part_headers()
            row = self.db.execute(asset_sql, (asset_ref,)).fetchone()
        metadata = json.loads(row[0])
        metadata["parts"] = []
        ids = {}
        for name, part_key, part in headers:
            ids[name] = part_key
            metadata["parts"].append(part)

        def read_node(part_id, depth, morton):
            with lock:
                reads = current_geometry_reads.get()
                if reads is not None:
                    reads.indexed_node_lookups += 1
                if material_pages and not include_surface:
                    return self._cached_node(ids[part_id], depth, morton, False, True)
                return self._node_for_reader(ids[part_id], depth, morton, include_surface)

        counts = {part["part_id"]: part.get("triangle_count", 0) for part in metadata["parts"]}

        def read_surface_faces(part_id, face_ids=None):
            if part_id not in ids:
                raise WorldError(f"unknown geometry part_id: {part_id}")
            with lock, self._index_lock:
                return read_faces(self.db, ids[part_id], counts[part_id], face_ids)

        def read_surface_bvh(part_id):
            return self._surface_bvh(asset_ref, part_id, ids[part_id], counts[part_id], lock)

        def read_section_bvh(part_id, plane_key):
            return self._surface_bvh(asset_ref, part_id, ids[part_id], counts[part_id], lock, section_plane=plane_key)

        return IndexedAsset(metadata, read_node, read_surface_faces, read_surface_bvh, read_section_bvh)

    def _surface_bvh(self, asset_ref, part_id, part_key, face_count, lock, *, section_plane=None):
        from ..geometry.assets.surface_bvh import SurfaceBVH

        if not 0 < face_count <= SURFACE_BVH_MAX_FACES:
            return None
        key = (asset_ref, part_id)
        reads = current_geometry_reads.get()
        with lock, self._index_lock:
            cached = self._surface_bvhs.get(key)
            if cached is not None:
                if section_plane is not None and not cached.done():
                    return None
                self._surface_bvhs.move_to_end(key)
                if reads is not None:
                    reads.surface_bvh_cache_hits += 1
            else:
                if section_plane is not None:
                    if face_count > SECTION_BVH_MAX_BUILD_FACES:
                        return None
                    first = self._first_section_planes.get(key)
                    if first is None:
                        self._first_section_planes[key] = section_plane
                        if len(self._first_section_planes) > SURFACE_BVH_CACHE_PARTS:
                            self._first_section_planes.popitem(last=False)
                        return None
                    if section_plane == first:
                        return None
                # Legacy projects can still prove separation from octree bounds alone.
                if self.db.execute("SELECT 1 FROM surface_face_sets WHERE part=?", (part_key,)).fetchone() is None:
                    return None
                if len(self._surface_bvhs) >= SURFACE_BVH_CACHE_PARTS:
                    oldest = next((k for k, value in self._surface_bvhs.items() if value.done()), None)
                    if oldest is None:
                        # Active builds remain shareable. This part can still use its octree.
                        return None
                    del self._surface_bvhs[oldest]
                triangles = read_faces(self.db, part_key, face_count, None)
                pending = Future()
                self._surface_bvhs[key] = pending
                self._first_section_planes.pop(key, None)
        # Preparing local bounds or waiting on another query must not hold the session lock.
        if cached is not None:
            return cached.result()
        try:
            tree = SurfaceBVH(triangles)
        except BaseException as exc:
            pending.set_exception(exc)
            with self._index_lock:
                if self._surface_bvhs.get(key) is pending:
                    del self._surface_bvhs[key]
            raise
        pending.set_result(tree)
        if reads is not None:
            reads.surface_bvh_builds += 1
        return tree

    def _ensure_octree_index(self, asset_ref):
        if not isinstance(asset_ref, str) or not asset_ref:
            raise WorldError("asset_ref must be a non-empty string")
        if self.db.execute("SELECT 1 FROM octree_parts WHERE asset_ref=? LIMIT 1", (asset_ref,)).fetchone():
            return
        # Databases saved before the node index keep the original manifests. Build the
        # index on the first local read. The savepoint also works inside an editing call.
        with self._index_savepoint():
            physical = self._stored_asset(asset_ref)
            manifest = validate_voxel_asset(_logical_asset(physical))
            self._clear_geometry_cache()
            self._index_octree(manifest, _encode_asset(physical))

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

    def read_octree_node(self, asset_ref, part_id, depth, morton, *, include_surface=False,
                         surface_offset=0, surface_limit=64):
        from ..geometry.assets.source_mesh import MAX_SURFACE_PAGE_SIZE, read_source_triangle_candidates

        if not isinstance(part_id, str) or not part_id:
            raise WorldError("part_id must be a non-empty string")
        if type(include_surface) is not bool:
            raise WorldError("include_surface must be a boolean")
        if type(surface_offset) is not int or surface_offset < 0:
            raise WorldError("surface_offset must be a non-negative integer")
        if type(surface_limit) is not int or not 1 <= surface_limit <= MAX_SURFACE_PAGE_SIZE:
            raise WorldError(f"surface_limit must be between 1 and {MAX_SURFACE_PAGE_SIZE}")
        self._ensure_octree_index(asset_ref)
        self._ensure_brick_layouts(asset_ref)
        row = self.db.execute("SELECT id,tree FROM octree_parts WHERE asset_ref=? AND part_id=?",
                              (asset_ref, part_id)).fetchone()
        if row is None:
            raise WorldError(f"unknown geometry part_id: {part_id}")
        part, raw = row

        def lookup(address):
            reads = current_geometry_reads.get()
            if reads is not None:
                reads.indexed_node_lookups += 1
            return self._node_for_reader(part, *address, include_surface)

        result = resolve_octree_address(asset_ref, part_id, json.loads(raw), lookup, depth, morton)
        refs = result["node"].get("surface_refs")
        if include_surface and refs:
            result["node"].pop("surface_refs", None)
            manifest = self.get_asset(asset_ref)
            source_bytes = self.surface_bytes(manifest)
            result["node"]["surface"] = read_source_triangle_candidates(
                source_bytes, manifest, part_id, refs, surface_offset, surface_limit
            )
        return result

    def _stored_asset(self, asset_ref):
        if not isinstance(asset_ref, str) or not asset_ref:
            raise WorldError("asset_ref must be a non-empty string")
        row = self.db.execute("SELECT manifest FROM assets WHERE id=?", (asset_ref,)).fetchone()
        if row is None:
            raise WorldError(f"unknown asset_ref: {asset_ref}")
        return json.loads(row[0])

    def get_asset(self, asset_ref):
        return _logical_asset(self._stored_asset(asset_ref))

    def put_geometry_blob(self, blob_ref, body):
        self.db.execute("INSERT OR IGNORE INTO geometry_blobs VALUES (?,?)", (blob_ref, sqlite3.Binary(body)))

    def surface_bytes(self, manifest):
        if manifest.get("source", {}).get("format") == "angrid_native":
            return b""
        if is_cell_derived_asset(manifest):
            raise WorldError("this cell-derived asset has no source mesh; use geometry-measure-cells")
        return self.get_geometry_blob(manifest.get("source_blob_ref"))

    def get_geometry_blob(self, blob_ref):
        row = self.db.execute("SELECT body FROM geometry_blobs WHERE id=?", (blob_ref,)).fetchone()
        if row is None:
            raise WorldError(f"unknown geometry source blob: {blob_ref}")
        body = bytes(row[0])
        reads = current_geometry_reads.get()
        if reads is not None:
            reads.source_blob_reads += 1
            reads.source_blob_bytes += len(body)
        return body

    def import_record(self, record):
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
            if manifest.get("source", {}).get("format") != "angrid_native":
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
                world, selection = apply_step(world, selection, step, i)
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
