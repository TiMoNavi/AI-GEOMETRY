"""Metadata, validation and copy identity for portable .angrid files."""

from contextlib import closing
from hashlib import sha256
import json
import re
import sqlite3

from ..geometry.assets.boundary_blocks import expand_boundary_blocks
from ..geometry.assets.brick_pages import iter_brick_pages
from ..geometry.assets.planar_blocks import expand_tree
from ..geometry.assets.voxel_assets import validate_voxel_asset
from .records import apply_step
from .store import APPLICATION_ID, BRICK_DB_VERSION, CHECKPOINT_INTERVAL
from ..core.errors import WorldError


DOCUMENT_VERSION = 1
DOCUMENT_ID = re.compile(r"[0-9a-f]{32}")

# Older production archives can also carry these data tables. Preserve their
# contents and admit only their exact DDL at the document boundary.
_ARCHIVE_SCHEMA = {
    name: f"""CREATE TABLE {name} (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), body TEXT NOT NULL)"""
    for name in ("project_geometry_settings", "project_task")
}
_ARCHIVE_SCHEMA["project_attachments"] = """CREATE TABLE project_attachments (
        file TEXT PRIMARY KEY, data BLOB NOT NULL)"""
for _name in ("octree_planar_blocks", "octree_boundary_blocks"):
    _ARCHIVE_SCHEMA[_name] = f"""CREATE TABLE {_name} (
                    part INTEGER NOT NULL REFERENCES octree_parts(id) ON DELETE CASCADE,
                    depth INTEGER NOT NULL, morton INTEGER NOT NULL, body TEXT NOT NULL,
                    PRIMARY KEY(part, depth, morton)) WITHOUT ROWID"""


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


def _check_rows(actual, expected):
    for row in expected:
        if actual.fetchone() != row:
            raise WorldError("stored brick layout or node index differs from its manifest")
    if actual.fetchone() is not None:
        raise WorldError("extra rows in stored brick layout or node index")


def _validate_brick_indexes(db, version, present):
    tables = ("octree_brick_layouts", "octree_brick_pages")
    if version == 1:
        for table in tables:
            if table in present and db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
                raise WorldError("brick index requires AnGrid database version 2")
        return
    if not set((*tables, "octree_parts", "octree_nodes", "octree_surface_refs")) <= present.keys():
        raise WorldError("missing brick index tables")
    if db.execute("""SELECT 1 FROM octree_brick_pages b LEFT JOIN octree_brick_layouts l USING(part)
                     WHERE l.part IS NULL LIMIT 1""").fetchone():
        raise WorldError("brick pages have no layout")
    rows = db.execute("""SELECT p.asset_ref,p.part_id,p.id,p.tree,l.version,l.root_depth
        FROM octree_parts p LEFT JOIN octree_brick_layouts l ON l.part=p.id ORDER BY p.asset_ref,p.id""")
    previous = None
    for ref, name, key, header, layout, cut in rows:
        if previous != ref:
            manifest = json.loads(db.execute("SELECT manifest FROM assets WHERE id=?", (ref,)).fetchone()[0])
            physical = {p["part_id"]: p["octree"] for p in manifest["parts"]}
            for part in manifest["parts"]:
                part["octree"] = expand_tree(expand_boundary_blocks(part["octree"]))
            validate_voxel_asset(manifest)
            if manifest["asset_ref"] != ref:
                raise WorldError("brick index references the wrong asset")
            trees = {p["part_id"]: p["octree"] for p in manifest["parts"]}
            previous = ref
        if name not in trees:
            raise WorldError("brick index refers to an unknown part")
        tree = trees[name]
        if json.loads(header) != {k: tree[k] for k in ("max_depth", "root_size_m", "origin_m", "default_leaf_state")}:
            raise WorldError("brick index root differs from its manifest")
        if layout is not None:
            if layout != 1 or cut != max(-1, tree["max_depth"] - 2):
                raise WorldError("invalid brick index layout depth or version")
            pages = db.execute("SELECT morton,payload FROM octree_brick_pages WHERE part=? ORDER BY morton", (key,))
            _check_rows(pages, ((root, payload) for _, root, payload in iter_brick_pages(tree)))
            nodes = (n for n in tree["nodes"] if cut < 0 or n["depth"] <= cut)
        else:
            # A version-2 file may still contain unmigrated flat or block parts.
            nodes = physical[name]["nodes"]
        nodes = sorted(nodes, key=lambda n: (n["depth"], n["morton"]))
        actual = db.execute("SELECT depth,morton,state,child_mask FROM octree_nodes WHERE part=? ORDER BY depth,morton",
                            (key,))
        _check_rows(actual, ((n["depth"], n["morton"], n.get("state"), n.get("child_mask")) for n in nodes))
        refs = db.execute("SELECT depth,morton,face_ids FROM octree_surface_refs WHERE part=? ORDER BY depth,morton",
                          (key,))
        _check_rows(refs, ((n["depth"], n["morton"], json.dumps(n["surface_refs"], separators=(",", ":")))
                           for n in nodes if "surface_refs" in n))


def validate_file(path, expected_schema):
    """Inspect a closed uploaded snapshot before allowing it to become an editable database."""
    with closing(open_readonly(path)) as db:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID or version not in (1, BRICK_DB_VERSION):
            raise WorldError("expected a native AnGrid document")
        present = file_schema(db)
        required = {"branches", "session", "steps", "checkpoints", "attempts", "receipts", "assets",
                    "geometry_blobs"}
        supported = {**expected_schema, **_ARCHIVE_SCHEMA}
        if not required <= present.keys() or any(supported.get(name) != sql for name, sql in present.items()):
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
        _validate_brick_indexes(db, version, present)
        active = db.execute("SELECT branch,revision FROM session WHERE singleton=1").fetchone()
        branch_rows = db.execute("SELECT name,parent,fork,head,tip,metadata FROM branches").fetchall()
        branches = {name: (parent, fork, head, tip) for name, parent, fork, head, tip, _ in branch_rows}
        if len(branches) != len(branch_rows):
            raise WorldError("duplicate document branches")
        for name, parent, fork, head, tip, raw_metadata in branch_rows:
            branch_metadata = json.loads(raw_metadata)
            if (not isinstance(branch_metadata, dict) or branch_metadata.get("record_format") != 1
                    or branch_metadata.get("branch") != name or branch_metadata.get("parent_branch") != parent
                    or branch_metadata.get("fork_step", 0) != fork or not (0 <= fork <= tip and 0 <= head <= tip)):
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


def validate_history(session, store):
    """Replay every branch from its initial snapshot and compare saved checkpoints."""
    for branch in store.branches():
        world, selection = store.snapshot(branch, 0)
        for index, step in enumerate(store.iter_steps(branch), 1):
            world, selection = apply_step(world, selection, step, index)
            if index % CHECKPOINT_INTERVAL == 0:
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


def validate_geometry(store):
    """Check each referenced asset and its source blob before publishing a document copy."""

    checked = set()
    for branch in store.branches():
        world, _ = store.snapshot(branch, 0)
        for entity in world["entities"]:
            reference = entity.get("geometry_ref")
            if reference:
                check_entity_asset(store, entity, reference, checked)
        for step in store.iter_steps(branch):
            for change in step["changes"]:
                entity = change.get("after")
                if entity:
                    reference = entity.get("geometry_ref")
                    if reference:
                        check_entity_asset(store, entity, reference, checked)
    for reference in checked:
        manifest = store.get_asset(reference)
        if manifest.get("source", {}).get("format") == "angrid_native":
            continue
        blob_ref = manifest["source_blob_ref"]
        body = store.get_geometry_blob(blob_ref)
        if blob_ref != "sha256:" + sha256(body).hexdigest():
            raise WorldError(f"geometry source digest does not match: {blob_ref}")
    validate_surface_face_indexes(store)


def validate_surface_face_indexes(store):
    """Check optional derived rows against the immutable source before trusting an upload."""
    from ..geometry.assets.source_mesh import load_source_part_meshes

    by_asset = {}
    for ref, part_id, key in store.db.execute("""SELECT p.asset_ref,p.part_id,p.id
            FROM surface_face_sets s JOIN octree_parts p ON p.id=s.part"""):
        by_asset.setdefault(ref, {})[part_id] = key
    for ref, keys in by_asset.items():
        manifest = validate_voxel_asset(store.get_asset(ref))
        if ref != manifest["asset_ref"]:
            raise WorldError("surface index asset hash differs from its manifest")
        parts = [p for p in manifest["parts"] if p["part_id"] in keys]
        if len(parts) != len(keys):
            raise WorldError("surface index refers to an unknown geometry part")
        source = store.surface_bytes(manifest)
        meshes = load_source_part_meshes(source, manifest, parts)
        for part, mesh in zip(parts, meshes, strict=True):
            key = keys[part["part_id"]]
            count = len(mesh.faces)
            declared, = store.db.execute("SELECT face_count FROM surface_face_sets WHERE part=?", (key,)).fetchone()
            if count != declared:
                raise WorldError("surface index face count differs from its source")
            rows = store.db.execute("SELECT face_id,vertices FROM surface_faces WHERE part=? ORDER BY face_id", (key,))
            triangles = mesh.vertices[mesh.faces].astype("<f8", copy=False)
            for i, triangle in enumerate(triangles):
                row = rows.fetchone()
                if row is None or row[0] != i or row[1] != triangle.tobytes():
                    raise WorldError("surface index triangle differs from its source")
            if rows.fetchone() is not None:
                raise WorldError("surface index contains extra triangles")


def check_entity_asset(store, entity, reference, checked):
    if reference not in checked:
        manifest = validate_voxel_asset(store.get_asset(reference))
        if manifest.get("asset_ref") != reference:
            raise WorldError(f"geometry asset reference differs: {reference}")
        checked.add(reference)
    manifest = store.get_asset(reference)
    if entity.get("local_bounds_m") != manifest.get("voxel_bounds_m"):
        raise WorldError(f"{entity['id']}: bounds differ from its referenced asset")


def default_document(store):
    schema = file_schema(store.db)
    if store.db.execute("SELECT 1 FROM document").fetchone():
        name = read_metadata(store.db)["name"]
    else:
        name = "默认工作台"
        stamp(store.db, "default", name)
    return schema, name


def document_metadata(path):
    with closing(open_readonly(path)) as db:
        return read_metadata(db)


def identify_copy(store, doc_id, name, *, operation=None, position=None):
    """Start the copy's retry lineage before publishing the closed file."""
    with store.atomic():
        stamp(store.db, doc_id, name)
        store.db.execute("DELETE FROM receipts")
        if position is not None:
            branch, step = position
            store.set_head(branch, step)
            store.set_state(branch, 0)
        if operation is not None:
            store.put_receipt(*operation)
