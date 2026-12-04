"""Metadata, validation and copy identity for portable .angrid files."""

from contextlib import closing
from hashlib import sha256
from itertools import zip_longest
import json
import re
import sqlite3

from ..geometry.assets.boundary_blocks import expand_boundary_blocks
from ..geometry.assets.brick_pages import brick_layout
from ..geometry.assets.planar_blocks import expand_tree
from ..geometry.assets.voxel_assets import validate_voxel_asset
from ..geometry.assets.volume import material_cell_counts, root_volume_summary
from ..geometry.queries.geometry_inspection import _part_occupied_bounds
from .records import apply_step
from .project_data import detach_workspace_state
from .store import APPLICATION_ID, BRICK_DB_VERSION, CHECKPOINT_INTERVAL, _encode_part_tree
from ..core.errors import WorldError


DOCUMENT_VERSION = 1
DOCUMENT_ID = re.compile(r"[0-9a-f]{32}")

# Keep exact legacy table definitions importable when the destination database
# was created by an older workbench version.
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


def _compare_index_rows(actual, expected):
    if any(a != b for a, b in zip_longest(actual, expected)):
        raise WorldError("stored brick layout or node index differs from its manifest")


def _check_node_rows(db, key, nodes):
    nodes = sorted(nodes, key=lambda n: (n["depth"], n["morton"]))
    rows = db.execute("SELECT depth,morton,state,child_mask FROM octree_nodes WHERE part=? ORDER BY depth,morton",
                      (key,))
    _compare_index_rows(rows, ((n["depth"], n["morton"], n.get("state"), n.get("child_mask")) for n in nodes))
    refs = db.execute("SELECT depth,morton,face_ids FROM octree_surface_refs WHERE part=? ORDER BY depth,morton",
                      (key,))
    _compare_index_rows(((d, m, json.dumps(json.loads(body))) for d, m, body in refs),
                        ((n["depth"], n["morton"], json.dumps(n["surface_refs"])) for n in nodes if "surface_refs" in n))


def _check_brick_part(db, key, root_depth, tree):
    depth, nodes, pages = brick_layout(tree)
    if depth != root_depth:
        raise WorldError("invalid brick index root depth")
    rows = db.execute("SELECT morton,payload FROM octree_brick_pages WHERE part=? ORDER BY morton", (key,))
    _compare_index_rows(rows, ((morton, body) for _, morton, body in pages))
    _check_node_rows(db, key, nodes)


def _has_blocks(db, key, tables):
    return any(db.execute(f"SELECT 1 FROM {table} WHERE part=? LIMIT 1", (key,)).fetchone() for table in tables)


def _check_block_rows(db, key, field, blocks):
    rows = db.execute(f"SELECT depth,morton,body FROM octree_{field} WHERE part=? ORDER BY depth,morton", (key,))
    kind = field.removesuffix("_blocks")
    for block in sorted(blocks, key=lambda b: (b["depth"], b["morton"])):
        row = rows.fetchone()
        if row is None or row[:2] != (block["depth"], block["morton"]):
            raise WorldError(f"{kind} block index differs from its asset")
        try:
            parsed = json.loads(row[2])
        except (TypeError, ValueError, RecursionError) as exc:
            raise WorldError(f"invalid {kind} block index body") from exc
        if json.dumps(parsed, sort_keys=True) != json.dumps(block, sort_keys=True):
            raise WorldError(f"{kind} block index differs from its asset")
    if rows.fetchone() is not None:
        raise WorldError(f"{kind} block index contains extra blocks")


def _validate_brick_indexes(db, version, present):
    brick_tables = ("octree_brick_layouts", "octree_brick_pages")
    if version == 1:
        if any(name in present and db.execute(f"SELECT 1 FROM {name} LIMIT 1").fetchone() for name in brick_tables):
            raise WorldError("stored brick layout requires a newer database version")
        return
    if not set((*brick_tables, "octree_parts", "octree_nodes", "octree_surface_refs")) <= present.keys():
        raise WorldError("missing brick index tables")
    if db.execute("""SELECT 1 FROM octree_brick_pages b LEFT JOIN octree_brick_layouts l USING(part)
                     WHERE l.part IS NULL LIMIT 1""").fetchone():
        raise WorldError("brick pages have no layout")

    block_tables = [t for t in ("octree_planar_blocks", "octree_boundary_blocks") if t in present]
    for ref, raw in db.execute("""SELECT id,manifest FROM assets
                                  WHERE EXISTS (SELECT 1 FROM octree_parts WHERE asset_ref=assets.id)"""):
        manifest = json.loads(raw)
        physical = {p["part_id"]: p["octree"] for p in manifest["parts"]}
        for part in manifest["parts"]:
            part["octree"] = expand_tree(expand_boundary_blocks(part["octree"]))
        validate_voxel_asset(manifest)
        if manifest["asset_ref"] != ref:
            raise WorldError("brick index references the wrong asset")
        parts = {p["part_id"]: p for p in manifest["parts"]}
        indexed = db.execute("""SELECT p.part_id,p.id,p.tree,l.version,l.root_depth FROM octree_parts p
            LEFT JOIN octree_brick_layouts l ON l.part=p.id WHERE p.asset_ref=?""", (ref,))
        for name, key, header, layout, root_depth in indexed:
            if name not in parts:
                raise WorldError("brick index refers to an unknown part")
            part = parts.pop(name)
            tree = part["octree"]
            expected = {k: tree[k] for k in ("origin_m", "max_depth", "root_size_m", "default_leaf_state")}
            if json.dumps(json.loads(header), sort_keys=True) != json.dumps(expected, sort_keys=True):
                raise WorldError("stored octree root differs from its manifest")
            if _has_blocks(db, key, block_tables):
                if version == 2 and layout is not None:
                    raise WorldError("hybrid brick and block indexes require database version 3")
                stored = physical[name]
                # A pre-index archive may retain a logical manifest after its first compact index was built.
                tree = (stored if "planar_blocks" in stored or "boundary_blocks" in stored
                        else _encode_part_tree(part))
                for field in ("planar_blocks", "boundary_blocks"):
                    if "octree_" + field in block_tables:
                        _check_block_rows(db, key, field, tree.get(field, ()))
                    elif tree.get(field):
                        raise WorldError(f"missing octree_{field} table")
            if layout is None:
                _check_node_rows(db, key, tree["nodes"])
            elif layout == 1:
                _check_brick_part(db, key, root_depth, tree)
            else:
                raise WorldError("invalid brick layout version")
        if parts:
            raise WorldError("incomplete octree part index")


def validate_file(path, expected_schema):
    """Inspect a closed uploaded snapshot before allowing it to become an editable database."""
    with closing(open_readonly(path)) as db:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID or version not in (1, 2, BRICK_DB_VERSION):
            raise WorldError("expected a native AnGrid document")
        present = file_schema(db)
        required = {"branches", "session", "steps", "checkpoints", "attempts", "receipts", "assets",
                    "geometry_blobs"}
        supported_schema = {**_ARCHIVE_SCHEMA, **expected_schema}
        if not required <= present.keys() or any(supported_schema.get(name) != sql for name, sql in present.items()):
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
    validate_block_indexes(store, checked, "planar")
    validate_block_indexes(store, checked, "boundary")
    validate_surface_face_indexes(store)


def validate_block_indexes(store, checked, kind):
    """Only trust virtual Morton reads whose complete block table matches the hashed tree."""
    field = {"planar": "planar_blocks", "boundary": "boundary_blocks"}[kind]
    table = "octree_" + field

    # Valid legacy files may have neither blocks nor a prepared octree index.
    # A missing table is recreated empty when the file is opened by BranchStore.
    relevant = store.db.execute(f"""
        SELECT id FROM assets WHERE instr(manifest, ?) > 0
        UNION
        SELECT p.asset_ref FROM {table} b JOIN octree_parts p ON p.id=b.part
    """, ('"' + field + '"',))
    for ref, in relevant:
        row = store.db.execute("SELECT manifest FROM assets WHERE id=?", (ref,)).fetchone()
        if row is None:
            raise WorldError(f"{kind} block index refers to an unknown asset")
        physical = json.loads(row[0])
        if physical.get("kind") != "voxel_octree":
            raise WorldError(f"{kind} block index requires an octree asset")
        if ref not in checked:
            manifest = validate_voxel_asset(store.get_asset(ref))
            if manifest["asset_ref"] != ref:
                raise WorldError(f"{kind} block asset hash differs from its manifest")
        keys = dict(store.db.execute("SELECT part_id,id FROM octree_parts WHERE asset_ref=?", (ref,)))
        parts = {part["part_id"]: part for part in physical["parts"]}
        if not keys:
            # Pre-index archives need only their verified manifest; first access rebuilds the whole asset.
            continue
        if keys.keys() != parts.keys():
            raise WorldError(f"incomplete or unknown part in {kind} block index")
        for name, part in parts.items():
            tree = part["octree"]
            part_key = keys.get(name)
            blocks = tree.get(field)
            has_rows = _has_blocks(store.db, part_key, (table,))
            if not has_rows and not blocks:
                continue
            if not has_rows:
                # Experimental v2 migrations kept the compact manifest but replaced *all*
                # virtual blocks with complete bricks. Reconstruct those pages before trusting them.
                layout = store.db.execute("SELECT root_depth FROM octree_brick_layouts WHERE part=?",
                                          (part_key,)).fetchone()
                if layout and not _has_blocks(store.db, part_key, ("octree_planar_blocks", "octree_boundary_blocks")):
                    try:
                        _check_brick_part(store.db, part_key, layout[0], expand_tree(expand_boundary_blocks(tree)))
                    except WorldError as exc:
                        raise WorldError(f"{kind} block index differs from its asset") from exc
                    continue
            if blocks is None:
                # Rebuilding a pre-index document may use a compact derived index
                # while its original canonical manifest still contains logical nodes.
                canonical = next(p for p in store.get_asset(ref)["parts"] if p["part_id"] == name)
                blocks = _encode_part_tree(canonical).get(field, [])
            _check_block_rows(store.db, part_key, field, blocks)


def validate_surface_face_indexes(store):
    """Check optional derived rows against the immutable source before trusting an upload."""
    from ..geometry.assets.source_mesh import load_source_part_meshes
    from ..geometry.io.prismatic_profile import profile_summary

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
            row = store.db.execute("SELECT metadata FROM octree_query_parts WHERE part=?", (key,)).fetchone()
            query_part = json.loads(row[0]) if row else {}
            if not isinstance(query_part, dict) or not isinstance(query_part.get("inventory", {}), dict):
                raise WorldError("malformed indexed part summary")
            inventory = query_part.get("inventory", {})
            saved_profile = part.get("prismatic_profile")
            saved_radial = part.get("radial_bounds")
            expected_inventory_profile = profile_summary(saved_profile) if saved_profile else None
            expected_inventory_radial = {"coordinate_space": "asset_local", **saved_radial} if saved_radial else None
            for header, name, expected in (
                (query_part, "prismatic_profile", saved_profile),
                (query_part, "radial_bounds", saved_radial),
                (inventory, "prismatic_profile_summary", expected_inventory_profile),
                (inventory, "radial_bounds", expected_inventory_radial),
            ):
                # Older indexes omit optional accelerators. Any published accelerator must
                # describe the same geometry as the content-addressed asset it will prune.
                if name in header and (expected is None or header[name] != expected):
                    raise WorldError("indexed geometric summary differs from its asset")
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
        parts = {p["part_id"]: p for p in manifest["parts"]}
        for name, body in store.db.execute("""SELECT p.part_id,q.metadata FROM octree_parts p
                JOIN octree_query_parts q ON p.id=q.part WHERE p.asset_ref=?""", (reference,)):
            header = json.loads(body)
            if name not in parts or not isinstance(header, dict) or not isinstance(header.get("inventory", {}), dict):
                raise WorldError("invalid material part index")
            part = parts[name]
            tree = part["octree"]
            counts = header.get("indexed_material_cell_counts")
            if "indexed_root_volume" in header:
                # JSON distinguishes booleans and rounded floats from exact dyadic integer counts.
                if json.dumps(header["indexed_root_volume"], sort_keys=True) != json.dumps(
                        root_volume_summary(tree), sort_keys=True):
                    raise WorldError("indexed root volume summary differs from the stored octree")
            if counts is not None and (not isinstance(counts, dict) or any(type(v) is not int for v in counts.values())
                                       or counts != material_cell_counts(tree)):
                raise WorldError("indexed material cell counts differ from the stored octree")
            if "indexed_unknown_leaf_count" in header and header["indexed_unknown_leaf_count"] != sum(
                    n.get("state") == "unknown" for n in tree["nodes"]):
                raise WorldError("indexed unknown count differs from the stored octree")
            inventory = header.get("inventory", {})
            if ("occupied_representation_bounds_m" in inventory and
                    inventory["occupied_representation_bounds_m"] != _part_occupied_bounds(part)):
                raise WorldError("indexed occupied envelope differs from the stored octree")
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


def archive_finding_evidence(db, source_id, lookup=None):
    """Execution ids belong to the source journal. Preserve that origin through every copy."""
    rows = db.execute("SELECT rowid,body FROM project_findings")
    for row_id, body in rows:
        finding = json.loads(body)
        ids = finding.get("evidence_call_ids")
        if not ids or "evidence_source" in finding:
            continue
        if (not isinstance(ids, list) or len(ids) > 256 or
                any(not isinstance(i, str) or len(i) > 19 or not i.isascii() or not i.isdecimal() for i in ids)):
            raise WorldError("invalid finding evidence IDs")
        calls = lookup(source_id, ids) if lookup else {}
        finding["evidence_source"] = {"document_id": source_id, "calls": calls}
        db.execute("UPDATE project_findings SET body=? WHERE rowid=?",
                   (json.dumps(finding, ensure_ascii=False, separators=(",", ":")), row_id))


def identify_copy(store, doc_id, name, *, operation=None, position=None):
    """Start the copy's retry lineage before publishing the closed file."""
    with store.atomic():
        stamp(store.db, doc_id, name)
        detach_workspace_state(store.db)
        store.db.execute("DELETE FROM receipts")
        if position is not None:
            branch, step = position
            store.set_head(branch, step)
            store.set_state(branch, 0)
        if operation is not None:
            store.put_receipt(*operation)
