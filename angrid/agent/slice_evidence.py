"""Read the actual cells accepted during a journalled ASCII slice observation."""

from ..geometry.assets.voxel_assets import MAX_OCTREE_DEPTH, _decode_morton


def slice_cell_evidence(calls, document_id, call):
    if call.get("status") != "ok" or call.get("tool") != "geometry-select-cells":
        return None
    result = call.get("result") or {}
    if not isinstance(result, dict) or not isinstance(result.get("ascii_slice"), dict):
        return None
    subject = result.get("subject")
    trace = (call.get("visualization") or {}).get("operation_trace") or {}
    if (not isinstance(subject, dict) or trace.get("operation") != call["tool"]
            or trace.get("call_id") != call["id"] or trace.get("capture_complete") is not True
            or any(trace.get(k) is None or trace[k] != subject.get(k) for k in ("entity_id", "part_id", "asset_ref"))
            or any(trace.get(k) is None or trace[k] != result.get(k) for k in
                   ("branch", "step", "geometry_version", "world_version"))):
        return None
    count, total = trace.get("selected_count"), trace.get("event_count")
    # Limited supplementary detail for small slices. Larger receipts retain their original preview.
    if type(count) is not int or type(total) is not int or not (0 < count <= 256 and count <= total <= 4096):
        return None
    page = calls.event_page(document_id, call["id"], 0, total)
    if not page or page["total"] != total or len(page["events"]) != total:
        return None
    selected = [event for event in page["events"] if event.get("action") == "select"]
    if len(selected) != count:
        return None
    groups = {}
    for event in selected:
        depth, morton, state = (event.get(k) for k in ("depth", "morton", "state"))
        if (type(depth) is not int or not 0 <= depth <= MAX_OCTREE_DEPTH
                or type(morton) is not int or not 0 <= morton < 8**depth
                or state not in ("mixed", "solid", "boundary", "unknown", "empty")):
            return None
        groups.setdefault(f"D{depth} {state}", []).append(_decode_morton(morton, depth))
    return {"source": "journal_select_events", "coordinate_space": "asset_local_grid_indices_xyz_at_each_depth",
            "tree": trace.get("tree"), "traversal_complete": trace.get("traversal_complete"),
            "selected_count": count, "selected_cells_xyz": {
                label: " ".join(f"({x},{y},{z})" for x, y, z in sorted(points))
                for label, points in groups.items()}}
