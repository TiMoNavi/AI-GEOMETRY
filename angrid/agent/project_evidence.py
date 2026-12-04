"""Read the project state and journal independently of the solver's report."""

from hashlib import sha256
import json
import os
from pathlib import Path
import re

from .cell_selection_evidence import link_cell_observations
from .slice_evidence import slice_cell_evidence
from ..core.validation import finite_number
from ..persistence.project_data import read_task


_SKIP_FIELDS = {"content_base64", "image_data", "vertices", "triangles", "events", "geometry_reads",
                "operation_trace", "review_geometry", "visualization", "source_message"}
_NOTES = {"project-save-finding", "project-list-findings"}
GENERATOR_SUFFIXES = {".mjs", ".js", ".py", ".ts", ".scad"}
_TEXT_SUFFIXES = GENERATOR_SUFFIXES | {".csv", ".txt", ".md", ".json"}
_FILE_SUFFIXES = _TEXT_SUFFIXES | {".angrid", ".glb", ".gltf", ".png", ".jpg", ".webp", ".pdf", ".stl",
                                    ".step", ".stp", ".obj", ".xlsx", ".svg"}


def _preview(value, *, depth=0):
    if isinstance(value, str):
        return value[:600] + "…[truncated]" if len(value) > 600 else value
    if isinstance(value, dict):
        if depth >= 6:
            return {"omitted_fields": len(value)}
        return {k: _preview(v, depth=depth + 1) for k, v in value.items() if k not in _SKIP_FIELDS}
    if isinstance(value, list):
        if depth >= 6:
            return {"omitted_items": len(value)}
        items = [_preview(v, depth=depth + 1) for v in value[:20]]
        if len(value) > len(items):
            items.append({"omitted_items": len(value) - len(items)})
        return items
    return value


def _world_witness(call):
    """Expose journalled coordinates that the ordinary result preview abbreviates."""
    result = call.get("result")
    if call.get("status") != "ok" or not isinstance(result, dict) or result.get("coordinate_space") != "world":
        return None
    tool = call.get("tool")
    if tool == "geometry-measure-section":
        field = "segments"
    elif tool == "geometry-measure-projection":
        # Replay polygons can also describe holes and uncovered regions. Only label
        # a single ring as the measured exterior when its role is unambiguous.
        regions = result.get("covered_regions")
        if (result.get("source_complete") is not True or result.get("coverage_window_uv_m") is not None
                or not isinstance(regions, list) or len(regions) != 1 or not isinstance(regions[0], dict)
                or regions[0].get("holes_uv_m") != []):
            return None
        field = "polygons"
    else:
        return None
    geometry = result.get("review_geometry") or (call.get("visualization") or {}).get("evidence")
    if not isinstance(geometry, dict):
        return None
    paths = geometry.get(field)
    if not isinstance(paths, list) or not paths or (field == "polygons" and len(paths) != 1):
        return None
    kept = []
    budget = 128
    for path in paths:
        if not isinstance(path, list) or len(path) > budget:
            break
        if ((field == "segments" and len(path) != 2) or (field == "polygons" and
                (len(path) < 4 or path[0] != path[-1])) or not all(isinstance(p, list) and len(p) == 3
                and all(finite_number(v) for v in p) for p in path)):
            return None
        kept.append(path)
        budget -= len(path)
    if kept:
        return {field: kept, "unit": "m", "partial_replay": bool(geometry.get("omitted_vertices"))
                or len(kept) != len(paths)}


def _file_records(workspace):
    records = {}
    if not workspace.is_dir() or workspace.is_symlink():
        return records
    for directory, subdirs, files in os.walk(workspace):
        folder = Path(directory)
        subdirs[:] = sorted(name for name in subdirs if not name.startswith(".")
                            and name != "node_modules" and not (folder / name).is_symlink()
                            and (folder / name).resolve().is_relative_to(workspace.resolve()))
        for name in sorted(files):
            path = folder / name
            suffix = path.suffix.lower()
            if (suffix not in _FILE_SUFFIXES or name.startswith(".") or path.is_symlink()
                    or not path.is_file() or not path.resolve().is_relative_to(workspace.resolve())):
                continue
            rel = path.relative_to(workspace).as_posix()
            try:
                digest = sha256()
                size = 0
                with path.open("rb") as fh:
                    preview = fh.read(2048)
                    digest.update(preview)
                    size += len(preview)
                    for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                        digest.update(chunk)
                        size += len(chunk)
                record = {"kind": "workspace_file", "file": rel, "bytes": size, "sha256": digest.hexdigest()}
                if suffix in _TEXT_SUFFIXES:
                    record["text_preview"] = preview.decode("utf-8", errors="replace")
                    record["preview_truncated"] = size > len(preview)
                records["file:" + rel] = record
            except OSError:
                records["file:" + rel] = {"kind": "unavailable", "file": rel}
            if len(records) >= 64:
                return records
    return records


def _prepared_sources(store, doc_id, tips):
    """Resolve planning hints against actual attachment bytes, indexed assets and historical instances."""
    task = read_task(store.db)
    scene = task.get("planning_scene")
    if not isinstance(scene, dict) or not isinstance(scene.get("models"), list):
        return {}
    files = {a["name"]: a for a in task["attachments"] if "summary" in a}
    records = {}
    for model in scene["models"]:
        if not isinstance(model, dict) or not isinstance(model.get("name"), str):
            continue
        attachment = files.get(model["name"])
        branch, step = model.get("source_branch"), model.get("source_step")
        if (not attachment or not isinstance(branch, str) or type(step) is not int
                or not 0 <= step <= tips.get(branch, -1)):
            continue
        entity = next((e for e in store.snapshot(branch, step)[0]["entities"]
                       if e["id"] == model.get("source_entity_id")), None)
        if not entity or not entity.get("geometry_ref") or entity["geometry_ref"] != model.get("asset_ref"):
            continue
        (data,) = store.db.execute("SELECT data FROM project_attachments WHERE file=?", (attachment["file"],)).fetchone()
        digest = sha256(data).hexdigest()
        # The manifest is the persisted content-addressed source of the index headers.
        asset = store.get_asset(entity["geometry_ref"])
        if (asset.get("source_blob_ref") != f"sha256:{digest}" or asset.get("source", {}).get("sha256") != digest
                or len(asset.get("parts", [])) != attachment["summary"].get("mesh_instances")):
            continue
        ref = f"input:{doc_id}:{attachment['file']}"
        records[ref] = {"kind": "prepared_attachment", "document_id": doc_id, "branch": branch, "step": step,
                        "attachment": attachment["name"], "source_sha256": digest, "entity_id": entity["id"],
                        "asset_ref": entity["geometry_ref"]}
        matrix = asset["source"].get("source_to_asset")
        if isinstance(matrix, list) and len(matrix) == 16:
            records[ref]["source_placement_m"] = [-matrix[i] for i in (3, 7, 11)]
    return records


def collect_project_evidence(documents, calls, document_id, trace_ids, *, workspace=None):
    """Read registered documents, immutable step addresses and receipts for just these attempts."""
    traces = tuple(dict.fromkeys(t for t in trace_ids if isinstance(t, str) and t))
    records, project_heads, snapshots, omissions = {}, {}, [], []
    pending = [document_id]
    fork_sources = {}
    visited = set()
    while pending:
        doc_id = pending.pop(0)
        if doc_id in visited:
            continue
        visited.add(doc_id)
        rows = []
        for trace in traces:
            boundary = None
            while True:
                page = calls.page(doc_id, trace_id=trace, limit=64, order="desc", boundary=boundary)
                for call in page["calls"]:
                    row = {k: call.get(k) for k in ("id", "tool", "status", "before", "after", "error",
                                                   "started_at", "finished_at")}
                    row.update(args=_preview(call.get("args")), result=_preview(call.get("result")))
                    if call.get("tool") == "project-save-finding" and isinstance(call.get("result"), dict):
                        pointers = call["result"].get("evidence_call_ids")
                        if isinstance(pointers, list):
                            row["result"]["evidence_call_ids"] = pointers
                    if witness := _world_witness(call):
                        row["world_witness"] = witness
                    receipt = call.get("visualization")
                    if isinstance(receipt, dict) and isinstance(receipt.get("cell_selections"), list):
                        row["cell_selections"] = receipt["cell_selections"]
                    if slice_cells := slice_cell_evidence(calls, doc_id, call):
                        row["slice_cells"] = slice_cells
                    rows.append(row)
                boundary = page.get("next_before")
                if boundary is None:
                    break
        rows.sort(key=lambda row: row["id"], reverse=True)
        links = link_cell_observations(rows)
        addresses = []
        for row in rows:
            result = row.get("result")
            tool = row.get("tool")
            ok = row.get("status") == "ok"
            if ok and tool in {"branch_project", "create_project"} and isinstance(result, dict):
                child = (result.get("document") or {}).get("id")
                source = result.get("source") or {}
                if (tool == "branch_project" and isinstance(child, str) and source.get("id") == doc_id
                        and isinstance(source.get("branch"), str) and type(source.get("step")) is int):
                    fork_sources[child] = {"document_id": doc_id, "branch": source["branch"], "step": source["step"]}
                if isinstance(child, str) and child not in visited:
                    pending.append(child)
            comparison = (result.get("comparison_snapshot") if ok and tool == "geometry-locate-bounds"
                          and isinstance(result, dict) else None)
            for position in (result, comparison, row.get("after"), row.get("before"), row.get("args")):
                if isinstance(position, dict):
                    step = position.get("head", position.get("step"))
                    if isinstance(position.get("branch"), str) and type(step) is int:
                        addresses.append((position["branch"], step))
            ref = f"call:{row['id']}"
            records[ref] = {
                "kind": "solver_note" if tool in _NOTES else "tool_receipt",
                "record_id": ref,
                "document_id": doc_id, "tool": tool, "status": row.get("status"),
                "before": row.get("before"), "after": row.get("after"),
                "args": row["args"], "result": result,
            }
            if row["id"] in links:
                records[ref]["observed_region_followup"] = links[row["id"]]
            if "slice_cells" in row:
                records[ref]["slice_cells"] = row["slice_cells"]
            if "world_witness" in row:
                records[ref]["world_witness"] = row["world_witness"]
            if not ok:
                records[ref]["error"] = _preview(row.get("error"))

        with documents.use(doc_id) as session, session.locked_store() as store:
            current = (session.branch, session.head)
            project_heads[doc_id] = {"branch": current[0], "head": current[1], "revision": session.revision}
            branches = store.branches()
            tips = {branch: store.tip(branch) for branch in branches}
            prepared = _prepared_sources(store, doc_id, tips)
            records.update(prepared)
            prepared_head = max((p["step"] for p in prepared.values() if p["branch"] == current[0]), default=None)
            if (prepared_head == current[1] and tips == {current[0]: prepared_head}
                    and all(all(isinstance(cursor, dict) and cursor.get("branch") == current[0]
                                and cursor.get("head") == cursor.get("tip") == prepared_head
                                for cursor in (row["before"], row["after"])) for row in rows)):
                # Bind the independent preparation snapshot, the call cursors and the final history tip.
                # Undo after an edit leaves a higher tip or an additional branch.
                for row in rows:
                    result = row.get("result") or {}
                    if (row["tool"] == "history_read" and row["status"] == "ok" and result.get("branch") == current[0]
                            and result.get("head") == result.get("tip") == prepared_head):
                        records[f"call:{row['id']}"]["inspected_prepared_snapshot"] = True
            addresses[:0] = [(r["branch"], r["step"]) for r in prepared.values()]
            addresses = list(dict.fromkeys([current, *((b, store.head(b)) for b in branches),
                                            *tips.items(), *addresses]))
            if len(addresses) > 64:
                omissions.append(f"{doc_id}: {len(addresses) - 64} older snapshots omitted")
            for branch, step in addresses[:64]:
                if branch not in tips or not 0 <= step <= tips[branch]:
                    continue
                world = session.world if (branch, step) == current else store.snapshot(branch, step)[0]
                ref = f"snapshot:{doc_id}:{branch}:{step}"
                address = {"document_id": doc_id, "branch": branch, "step": step}
                entities = world["entities"]
                records[ref] = {"kind": "project_snapshot", **address, "current": (branch, step) == current,
                                "world_version": world["version"], "cell_size_m": world.get("cell_size_m"),
                                "entity_count": len(entities), "entities": [_preview(e) for e in entities[:200]],
                                "omitted_entities": max(0, len(entities) - 200)}
                if doc_id in fork_sources:
                    records[ref]["fork_source"] = fork_sources[doc_id]
                snapshots.append({**address, "record": ref})
    workspace = Path(workspace) if workspace is not None else Path.home() / ".angrid" / "solver-workspaces" / document_id
    records.update(_file_records(workspace))
    return {"project_heads": project_heads, "snapshots": snapshots, "records": records, "omissions": omissions}


def _compact_fields(value, depth=0):
    if isinstance(value, dict):
        return {k: _compact_fields(v, depth + 1) for k, v in value.items()
                if depth < 3 or not isinstance(v, (dict, list))}
    if isinstance(value, list):
        if len(value) <= 4 and all(not isinstance(v, (dict, list)) for v in value):
            return value
        limit = 4 if depth < 3 else 1
        return ([_compact_fields(v, depth + 1) for v in value[:limit]]
                + ([{"omitted_items": len(value) - limit}] if len(value) > limit else []))
    return value


_CALL_LIST = r"\d{1,19}(?:\s*(?:[-–—~～至、,，和与/／]|及)\s*\d{1,19})*(?![.\d])"


def _cited_calls(claim, records):
    """Report citations guide selection only. Resolve every pointer against this run's journal."""
    claim = (claim or "").replace("**", "").replace("`", "")
    groups = re.findall(r"(?:回执|工程事实|(?<!\w)call:)\s*(?:分别为|为|号)?\s*[：:#]?\s*(" + _CALL_LIST + ")", claim, re.I)
    columns = []
    for line in claim.splitlines():
        if "|" not in line:
            columns = []
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if all(re.fullmatch(r":?-+:?", cell) for cell in cells):
            continue
        if any("回执" in cell for cell in cells):
            columns = [i for i, cell in enumerate(cells) if "回执" in cell]
        else:
            groups.extend(cells[i] for i in columns if i < len(cells) and re.fullmatch(_CALL_LIST, cells[i]))
    actual = {int(key[5:]): key for key in records if re.fullmatch(r"call:\d+", key)}
    cited = set()
    for group in groups:
        for start, end in re.findall(r"(\d+)(?:\s*[-–—~～至]\s*(\d+))?", group):
            if end:
                cited.update(ref for i, ref in actual.items() if int(start) <= i <= int(end))
            elif int(start) in actual:
                cited.add(actual[int(start)])
    linked = set()
    pending = list(cited)
    seen = set(cited)
    while pending:
        ref = pending.pop()
        rec = records[ref]
        if rec["kind"] == "solver_note" and rec.get("status") == "ok" and isinstance(rec.get("result"), dict):
            for call_id in rec["result"].get("evidence_call_ids", []):
                key = f"call:{call_id}"
                if isinstance(call_id, (int, str)) and key in records and key not in seen:
                    seen.add(key)
                    linked.add(key)
                    pending.append(key)
    return cited, linked


def model_evidence(evidence, max_chars=80_000, *, solver_claim=""):
    """Bound the model input. Preserve readbacks, current worlds and actual receipts first."""
    linked = {parent["from"] for row in evidence["records"].values()
              if (parent := row.get("observed_region_followup"))}
    cited, note_links = _cited_calls(solver_claim, evidence["records"])
    def priority(item):
        record = item[1]
        if record["kind"] == "verified_export":
            return 0
        if record["kind"] == "prepared_attachment" or record["kind"] == "project_snapshot" and record.get("current"):
            return 1
        if item[0] in cited and record["kind"] == "solver_note":
            return 2
        if record["kind"] == "tool_receipt" and (record.get("tool", "").startswith("motion-check-")
                or record.get("observed_region_followup") or item[0] in linked):
            return 3
        if item[0] in cited or item[0] in note_links:
            return 4
        if record["kind"] == "tool_receipt" and record.get("status") == "ok":
            return 5
        return 6

    available = {}
    # A bounded second tier retains independent measurements from later working copies
    # without displacing anchors, sweeps or other evidence selected by the first tier.
    extra_chars = max_chars // 3
    omitted = []
    for key, value in sorted(evidence["records"].items(), key=priority):
        encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        if len(encoded) > 10_000 and value["kind"] == "project_snapshot":
            value = {**value, "entities": [e.get("id") for e in value["entities"]], "detail_limited": True}
            encoded = json.dumps(value, ensure_ascii=False)
        if len(encoded) > 3500 and value["kind"] == "tool_receipt":
            # Keep typed outcomes, scope and snapshot addresses available to the checker.
            # A truncated JSON string discards even top-level booleans such as penetration.
            value = {**value, "args": _compact_fields(value.get("args")),
                     "result": _compact_fields(value.get("result")), "detail_limited": True}
            encoded = json.dumps(value, ensure_ascii=False)
        if len(encoded) > max_chars and available:
            result = value.get("result")
            if (value.get("kind") == "tool_receipt" and value.get("status") == "ok" and isinstance(result, dict)
                    and (value["tool"] in ("geometry-inspect-planar-patch", "geometry-measure-section")
                         or isinstance(result.get("step"), dict))):
                fields = ("branch", "step", "entity_id", "part_id", "asset_ref", "coordinate_space", "rotation_axes",
                          "translation_m", "normal", "plane_normal", "plane_point_m", "bounds_m", "patch_area_m2",
                          "selected_face_count", "seed_face_id", "section_area_m2", "complete_for_section", "stop_reason")
                short = {k: value[k] for k in ("kind", "document_id", "tool", "status") if k in value}
                short.update(result={k: result[k] for k in fields if k in result}, detail_limited=True)
                if "world_witness" in value:
                    short["world_witness"] = value["world_witness"]
                cost = len(json.dumps(short, ensure_ascii=False)) + len(key)
                if cost <= extra_chars:
                    extra_chars -= cost
                    available[key] = short
                    continue
            omitted.append(key)
            continue
        max_chars -= len(encoded) + len(key)
        available[key] = value
    catalog = {}
    for key, record in evidence["records"].items():
        if key not in available or available[key].get("detail_limited"):
            info = {f: record[f] for f in ("kind", "tool", "status", "document_id", "branch", "step") if f in record}
            before = record.get("before") or {}
            if "branch" in before and "head" in before:
                info.update(branch=before["branch"], step=before["head"])
            catalog[key] = info
    return {**evidence, "records": available, "record_catalog": catalog, "omissions": [*evidence.get("omissions", []),
            *([f"{len(omitted)} records omitted to fit input"] if omitted else [])]}
