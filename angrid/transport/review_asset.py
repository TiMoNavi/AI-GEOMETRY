"""Asset-local observations that have a frame of their own before an entity exists."""

import re

from ..core.errors import WorldError
from ..geometry.assets.source_mesh import MAX_SURFACE_PAGE_SIZE
from .review_evidence import finite, identifier, vector


def _boxes(entries, field="bounds_m"):
    boxes = []
    for entry in entries if isinstance(entries, list) else ():
        box = entry.get(field) if isinstance(entry, dict) else None
        if (isinstance(box, dict) and vector(box.get("min"), 3) and vector(box.get("max"), 3)
                and all(lo <= hi for lo, hi in zip(box["min"], box["max"]))):
            boxes.append({"min": box["min"], "max": box["max"]})
    return boxes


def _count(value):
    return type(value) is int and value >= 0


def verified_component_page(call, session):
    """Read the recorded page from its content-addressed asset, checking surviving journal evidence."""
    if call.get("tool") != "analyze_geometry_components" or call.get("status") != "ok":
        return None
    args, result = call.get("args"), call.get("result")
    if not isinstance(args, dict) or not isinstance(result, dict):
        return None
    asset = call.get("visualization", {}).get("asset_geometry", {})
    page = asset.get("page")
    ref, part, component = (asset.get(k) for k in ("asset_ref", "part_id", "component_id"))
    selected = result.get("selected_component")
    if (not isinstance(page, dict) or not isinstance(selected, dict)
            or not re.fullmatch(r"sha256:[a-f0-9]{64}", ref or "")
            or (args.get("asset_ref"), args.get("part_id"), args.get("component_id")) != (ref, part, component)
            or (result.get("asset_ref"), result.get("part_id"), selected.get("component_id")) != (ref, part, component)
            or args.get("include_triangles") is not True or selected.get("coordinate_space") != "asset_local"
            or result.get("connectivity_method") != "shared_indexed_vertex"
            or result.get("component_semantics") != "topological_surface_connectivity_only"):
        return None
    count = page["count"]
    if (not 0 < count <= MAX_SURFACE_PAGE_SIZE or page["offset"] != args.get("face_offset", 0)
            or count != min(args.get("face_limit", 64), page["total"] - page["offset"])):
        return None
    with session.locked_store():
        replayed = session._analyze_geometry_components(
            ref, part, component_id=component, face_offset=page["offset"], face_limit=count,
            triangle_budget=args.get("triangle_budget", 100_000), include_triangles=True)
    current = replayed["selected_component"]
    keys = ("face_offset", "next_face_offset", "face_count", "component_id", "bounds_m", "coordinate_space")
    if replayed["asset_ref"] != ref or any(current[k] != selected.get(k) for k in keys):
        raise WorldError("原资产页面与历史几何信息不一致")
    for key in ("face_ids", "triangles_m"):
        recorded = selected.get(key)
        if not isinstance(recorded, list) or not recorded:
            return None
        prefix = recorded[:-1] if isinstance(recorded[-1], dict) else recorded
        if (not prefix or current[key][:len(prefix)] != prefix or len(current[key]) != count
                or (prefix != recorded and recorded[-1] != {"omitted_items": count - len(prefix)})
                or (prefix == recorded and len(prefix) != count)):
            raise WorldError("原资产页面与历史留存的面编号或顶点不一致")
    return {**asset, "triangles": current["triangles_m"], "retained_triangle_count": len(asset["triangles"]),
            "triangle_source": "verified_asset_page"}


def _add_page_hint(receipt, asset):
    page = asset.get("page")
    if not isinstance(page, dict) or "next_face_offset" in asset:
        return
    offset, count, total = (page.get(k) for k in ("offset", "count", "total"))
    if not all(map(_count, (offset, count, total))) or offset + count > total or count > MAX_SURFACE_PAGE_SIZE:
        return
    end = offset + count
    if count == 0 and end < total:
        return
    asset["next_face_offset"] = end if end < total else None
    hint = f"下一页 face_offset={end}" if end < total else "已到该分量页尾"
    receipt["evidence_summary"] = " · ".join(filter(None, (receipt.get("evidence_summary"), hint)))


def add_asset_observation(receipt, result):
    if not isinstance(result, dict) or not identifier(result.get("asset_ref")):
        return
    if "asset_geometry" in receipt:
        if isinstance(receipt["asset_geometry"], dict):
            _add_page_hint(receipt, receipt["asset_geometry"])
        return
    asset = {"asset_ref": result["asset_ref"], "bounds": [], "triangles": []}
    part = result.get("part_id")
    if identifier(part):
        asset["part_id"] = part
    selected = result.get("selected_component")
    if isinstance(selected, dict) and identifier(selected.get("component_id")):
        if selected.get("coordinate_space") != "asset_local" and (
                "coordinate_space" in selected or result.get("component_semantics") != "topological_surface_connectivity_only"):
            return
        asset["component_id"] = selected["component_id"]
        asset["bounds"] = _boxes([selected])
        offset, total = selected.get("face_offset"), selected.get("face_count")
        if not (_count(offset) and _count(total) and offset <= total and "next_face_offset" in selected):
            return
        next_offset = selected["next_face_offset"]
        if next_offset is not None and not (_count(next_offset) and offset < next_offset < total):
            return
        end = next_offset if next_offset is not None else total
        if not _count(end) or not offset <= end <= min(total, offset + MAX_SURFACE_PAGE_SIZE):
            return
        count = end - offset
        asset["page"] = {"offset": offset, "count": count, "total": total}
        triangles = selected.get("triangles_m")
        if selected.get("coordinate_space") == "asset_local" and isinstance(triangles, list):
            asset["triangles"] = [triangle for triangle in triangles[:count] if isinstance(triangle, list)
                                  and len(triangle) == 3 and all(vector(vertex, 3) for vertex in triangle)]
        verdict = f"读取第 {offset + 1}–{end} 个面，共 {total} 个" if count else f"读到页尾，共 {total} 个面"
        sample = len(asset["triangles"])
        note = f"本页返回 {count} 个面，回执留存 {sample} 个面的顶点" if count else "本页为空"
    elif result.get("component_semantics") == "topological_surface_connectivity_only":
        asset["bounds"] = _boxes(result.get("components"))
        count = result.get("observed_component_count")
        if not _count(count):
            return
        verdict = f"观察到 {count} 个连通表面组件"
        note = f"回执留存 {len(asset['bounds'])} 个组件包围框"
    elif result.get("coordinate_space") == "asset_local" and _count(result.get("triangles_examined")):
        verdict = f"检查 {result['triangles_examined']} 个三角面"
        if finite(result.get("top_z_m")):
            verdict += f"，检查高度 Z = {result['top_z_m']:.6g} m"
        unresolved = result.get("unresolved")
        issues = [v["reason"] for v in unresolved if isinstance(v, dict) and identifier(v.get("reason"))] if isinstance(unresolved, list) else []
        reasons = {"no_upward_horizontal_patch_at_requested_height": "指定高度未找到朝上的水平面片"}
        note = " · ".join(reasons.get(issue, issue) for issue in issues)
    elif isinstance(result.get("parts"), list) and isinstance(result.get("import_report"), dict):
        reported = result["import_report"].get("part_count")
        if not _count(reported):
            return
        asset["bounds"] = _boxes(result["parts"], "source_geometry_bounds_m") or _boxes(result["parts"])
        verdict = f"资产含 {reported} 个部件"
        note = f"回执留存 {len(asset['bounds'])} 个部件包围框"
    else:
        return
    receipt.setdefault("result_summary", " · ".join(filter(None, [asset.get("part_id"), verdict])))
    if note:
        previous = receipt.get("evidence_summary", "")
        if note not in previous.split(" · "):
            receipt["evidence_summary"] = " · ".join(filter(None, [previous, note]))
    if asset["bounds"] or asset["triangles"] or "page" in asset:
        receipt["asset_geometry"] = asset
        _add_page_hint(receipt, asset)
