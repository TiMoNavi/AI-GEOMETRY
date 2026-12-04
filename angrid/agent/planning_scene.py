"""Prepare uploaded geometry and read the live project snapshot used for planning."""

from hashlib import sha256
from itertools import count
from pathlib import Path

from ..core.errors import WorldError
from ..core.validation import finite_number
from ..core.world import cube_local_bounds_m, placed_bounds, world_poses
from ..importers.gltf import project_model_attachment
from ..persistence.project_data import MAX_ATTACHMENT_BYTES, read_task


_ENTITY_LIMIT = 64
_PART_LIMIT = 96


def _write(session, tool, args, message, call_id=None):
    response = session.invoke(tool, args, source_message=message, expected_revision=session.revision, call_id=call_id)
    if response["status"] != "ok":
        raise WorldError(f"{message}：{response.get('error', '操作失败')}")
    return response["result"]


def _placement(store, name, digest, previous):
    key = sha256((name + "\0" + digest).encode()).hexdigest()
    for attempt in count(1):
        call_id = f"planning-placement-{key}-{attempt}"
        prior = store.get_receipt(call_id)
        if prior is None:
            return call_id, previous.get((name, digest))
        if prior[1]["status"] == "ok":
            receipt = prior[1]
            args = receipt["result"]["step"]["args"]
            return call_id, {"asset_ref": args["asset_ref"], "source_entity_id": args["entity_id"],
                             "source_branch": receipt["state"]["branch"], "source_step": receipt["state"]["head"]}


def _attachment(session, name, path, digest, pitch, available, placement_key, prior):
    source_path = f"attachment:{name}"
    source = {"name": name, "source_path": source_path, "sha256": digest}
    entities = session.world["entities"]
    if prior:
        # An undo, branch switch or subsequent geometry edit belongs to the user.
        match = next((e for e in entities if e["id"] == prior["source_entity_id"]), None)
        status = "absent_from_current_snapshot"
        if match is not None:
            status = "present" if match.get("geometry_ref") == prior["asset_ref"] else "geometry_changed"
        return {**source, **prior, "entity_ids": [match["id"]] if match else [], "status": status}

    # Existing projects may have imported the same bytes at a different grid resolution
    # or from a library path. Preserve the instances and their current world poses.
    matches = available.pop(digest, [])
    if matches:
        return {**source, "asset_ref": matches[0]["geometry_ref"], "entity_ids": [e["id"] for e in matches],
                "source_branch": session.branch, "source_step": session.head,
                "source_entity_id": matches[0]["id"], "status": "present"}

    token = project_model_attachment.set((source_path, path))
    try:
        imported = _write(session, "import_model", {"source_path": source_path, "voxel_size_m": pitch},
                          f"为任务规划导入附件 {name}")
    finally:
        project_model_attachment.reset(token)
    matrix = imported["source"]["source_to_asset"]
    shift = [-matrix[i] for i in (3, 7, 11)]
    occupied = {e["id"] for e in entities}
    stem = Path(name).stem or "model"
    entity_id = stem
    for suffix in count(2):
        if entity_id not in occupied:
            break
        entity_id = f"{stem}-{suffix}"
    _write(session, "instantiate_geometry_asset", {"asset_ref": imported["asset_ref"], "entity_id": entity_id,
           "translation_m": shift, "base_version": session.world["version"]}, f"按文件场景原位放置 {name}", placement_key)
    return {**source, "asset_ref": imported["asset_ref"], "entity_ids": [entity_id], "source_branch": session.branch,
            "source_step": session.head, "source_entity_id": entity_id, "status": "present"}


def _placed_box(box, axes, shift):
    if box is None:
        return None
    result = placed_bounds(box, axes, shift)
    return result if all(finite_number(value) for corner in result.values() for value in corner) else None


def _part_snapshot(part, axes, shift):
    result = {"part_id": part["part_id"]}
    for key in ("voxel_size_m", "finest_cell_size_m", "occupancy_semantics", "closed_mesh", "source_volume_classification"):
        if part.get(key) is not None:
            result[key] = part[key]
    for basis in ("source_geometry_bounds_m", "occupied_representation_bounds_m"):
        box = _placed_box(part.get(basis), axes, shift)
        if box is not None:
            result.update(world_bounds_m=box, bounds_basis=basis)
            break
    else:
        result["world_bounds_m"] = None
    return result


def _scene(session, store, models):
    world = session.world
    poses = world_poses(world)
    rows = []
    parts_left = _PART_LIMIT
    for entity in world["entities"][:_ENTITY_LIMIT]:
        entity_id = entity["id"]
        axes, shift = poses[entity_id]
        row = {"id": entity_id, "parent_id": entity.get("parent_id"),
               "world_translation_m": list(shift), "world_rotation_axes": list(axes)}
        rows.append(row)
        if entity.get("kind") == "assembly":
            row["kind"] = "assembly"
            continue
        ref = entity.get("geometry_ref")
        box = entity["local_bounds_m"] if ref else cube_local_bounds_m(world, entity)
        row.update(kind="model" if ref else "cube", world_bounds_m=_placed_box(box, axes, shift))
        if ref:
            inventory = store.inventory_page(ref, 0, max(1, parts_left))
            parts = inventory["parts"][:parts_left]
            row.update(asset_ref=ref, part_count=inventory["part_count"], parts_omitted=inventory["part_count"] - len(parts),
                       parts=[_part_snapshot(p, axes, shift) for p in parts])
            parts_left -= len(parts)
    return {"branch": session.branch, "step": session.head, "world_version": world["version"],
            "entity_count": len(world["entities"]), "entities": rows, "entities_omitted": len(world["entities"]) - len(rows),
            "models": models, "coordinate_space": "AnGrid world, Z-up, metres",
            "bounds_basis": "World-axis-aligned envelopes of the transformed local boxes. "
                            "Part bounds identify the source geometry or occupied-cell envelope used."}


def solver_start_snapshot(session, store, planned):
    """Bind a turn to the current cursor, reusing the planner inventory only at the same snapshot."""
    cursor = {"branch": session.branch, "step": session.head, "world_version": session.world["version"]}
    current = {**cursor, "session_id": session.session_id, "revision": session.revision}
    if isinstance(planned, dict) and all(planned.get(k) == v for k, v in cursor.items()) and "entities" in planned:
        return {**current, "inventory": "planning_scene"}
    entities = session.world["entities"]
    instances = []
    assets = {}
    parts_left = _PART_LIMIT
    for entity in entities[:_ENTITY_LIMIT]:
        row = {"entity_id": entity["id"]}
        if ref := entity.get("geometry_ref"):
            row["asset_ref"] = ref
            if ref not in assets:
                header = store.inventory_page(ref, 0, max(1, parts_left))
                names = [p["part_id"] for p in header["parts"][:parts_left]]
                assets[ref] = {"part_ids": names, "parts_omitted": header["part_count"] - len(names)}
                parts_left -= len(names)
        instances.append(row)
    return {**current, "entities": instances, "assets": assets, "entities_omitted": len(entities) - len(instances)}


def prepare_planning_scene(documents, doc_id, models, settings):
    """Materialize project-owned attachments once and summarize the current posed entities."""
    inputs = []
    total = 0
    for name, path in models:
        total += path.stat().st_size
        if total > MAX_ATTACHMENT_BYTES:
            raise WorldError("模型附件合计超过 32 MiB")
        inputs.append((name, path, sha256(path.read_bytes()).hexdigest()))
    with documents.use(doc_id) as session, session.locked_store() as store:
        available = {}
        task = read_task(store.db)
        previous = {}
        for version in [*task.get("brief_history", []), task]:
            scene = version.get("planning_scene")
            if isinstance(scene, dict):
                for model in scene.get("models", []):
                    keys = ("source_entity_id", "source_branch", "source_step", "asset_ref")
                    if isinstance(model, dict) and all(k in model for k in (*keys, "name", "sha256")):
                        previous[model["name"], model["sha256"]] = {k: model[k] for k in keys}
        placements = [_placement(store, name, digest, previous) for name, _, digest in inputs]
        managed_ids = {prior["source_entity_id"] for _, prior in placements if prior}
        if any(prior is None for _, prior in placements):
            expected_parts = {a["name"]: a["summary"].get("mesh_instances")
                              for a in task.get("attachments", []) if "summary" in a}
            expected = {digest: expected_parts.get(name) for name, _, digest in inputs}
            refs = {e["geometry_ref"] for e in session.world["entities"] if e.get("geometry_ref")}
            by_ref = {}
            for ref in refs:
                # The indexed header includes the source digest and needs no triangle or cell reads.
                header = store.indexed_asset(ref, None, part_ids=[])
                digest = header.get("source", {}).get("sha256")
                if digest in expected and expected[digest] in (None, header["inventory"]["part_count"]):
                    by_ref[ref] = digest
            for entity in session.world["entities"]:
                digest = by_ref.get(entity.get("geometry_ref"))
                if digest is not None and entity["id"] not in managed_ids:
                    available.setdefault(digest, []).append(entity)
        prepared = [_attachment(session, name, path, digest, settings["import_voxel_size_m"], available, key, prior)
                    for (name, path, digest), (key, prior) in zip(inputs, placements)]
        return _scene(session, store, prepared)
