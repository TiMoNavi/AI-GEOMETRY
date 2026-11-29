"""Match a scoped follow-up to an address that an earlier observation actually returned."""

from datetime import datetime

from ..geometry.assets.voxel_assets import MAX_OCTREE_DEPTH


def _valid_address(depth, morton):
    return (type(depth) is int and 0 <= depth <= MAX_OCTREE_DEPTH
            and type(morton) is int and 0 <= morton < 8**depth)


def _addresses(items, *, observed=False):
    addresses = set()
    for item in items if isinstance(items, list) else ():
        if isinstance(item, dict):
            if observed and ("evidence_depth" in item or "evidence_morton" in item):
                depth, morton = item.get("evidence_depth"), item.get("evidence_morton")
            else:
                depth, morton = item.get("depth"), item.get("morton")
            if _valid_address(depth, morton):
                addresses.add((depth, morton))
    return addresses


def _compact_selection(call, subject, source):
    groups = call.get("cell_selections")
    for group in groups if isinstance(groups, list) else ():
        if not isinstance(group, dict) or group.get("path") != "selection" or group.get("source") != source:
            continue
        if (group.get("entity_id") != subject["entity_id"] or group.get("part_id") != subject["part_id"]
                or group.get("asset_ref", subject["asset_ref"]) != subject["asset_ref"]):
            continue
        returned, observed = set(), set()
        items = group.get("addresses")
        for item in items if isinstance(items, list) else ():
            if not isinstance(item, (tuple, list)) or len(item) not in (2, 4):
                continue
            depth, morton = item[:2]
            if not _valid_address(depth, morton):
                continue
            returned.add((depth, morton))
            if source != "result" or len(item) != 4:
                continue
            actual_depth, actual_morton = item[2:]
            if (_valid_address(actual_depth, actual_morton) and actual_depth <= depth
                    and morton >> (3 * (depth - actual_depth)) == actual_morton):
                observed.add((actual_depth, actual_morton))
        return returned, observed
    return None


def _time(value):
    try:
        stamp = datetime.fromisoformat(value)
        return stamp if stamp.tzinfo is not None else None
    except (TypeError, ValueError):
        return None


def link_cell_observations(calls):
    """Use only returned addresses and witnessed children. A truncated list proves only its retained entries."""
    previous = {}
    links = {}
    for call in sorted(calls, key=lambda c: c["id"]):
        if call.get("status") != "ok":
            continue
        tool = call.get("tool")
        if tool not in {"geometry-select-cells", "geometry-observe-cells", "geometry-prioritize-cell-regions",
                        "geometry-check-cell-passage", "geometry-read-cell-surface", "geometry-measure-cells"}:
            continue
        result, args = call.get("result"), call.get("args")
        if not isinstance(result, dict) or not isinstance(args, dict):
            continue
        subject = result.get("selection") or result.get("subject") or result
        if not isinstance(subject, dict):
            continue
        scope = (result.get("branch"), result.get("step"), subject.get("asset_ref"),
                 subject.get("entity_id"), subject.get("part_id"))
        if type(scope[1]) is not int or not all(isinstance(x, str) and x for x in (scope[0], *scope[2:])):
            continue
        chosen = args.get("selection") or {}
        inputs = _addresses(chosen.get("regions")) if isinstance(chosen, dict) else set()
        compact_input = _compact_selection(call, subject, "request")
        if compact_input is not None:
            inputs = compact_input[0]
        cells = _addresses(result.get("cells"), observed=True)
        returned = set()
        if tool == "geometry-select-cells":
            compact_result = _compact_selection(call, subject, "result")
            if compact_result is not None:
                returned, cells = compact_result
            else:
                returned = _addresses(subject.get("regions"))
        elif tool == "geometry-prioritize-cell-regions":
            returned = _addresses(subject.get("regions"))
        elif tool == "geometry-observe-cells":
            returned = cells
        if tool == "geometry-check-cell-passage":
            inputs = _addresses([args.get("region")])
            recheck = result.get("recheck") or {}
            if isinstance(recheck, dict) and isinstance(recheck.get("selection"), dict):
                cells |= _addresses(recheck["selection"].get("regions"))
            cells |= _addresses(result.get("witness_path"))
        elif tool in ("geometry-observe-cells", "geometry-read-cell-surface"):
            inputs = _addresses([args])
        started = _time(call.get("started_at"))
        descendants = {}
        if inputs:
            for cell in sorted(cells):
                depth, morton = cell
                while depth:
                    depth, morton = depth - 1, morton >> 3
                    if (depth, morton) in inputs:
                        descendants.setdefault((depth, morton), cell)
        for depth, morton in sorted(inputs):
            sources = previous.get((*scope, depth, morton), ())
            source = next((c for end, c in reversed(sources) if started and end <= started), None)
            if source is None:
                continue
            descendant = descendants.get((depth, morton))
            leaf = (tool == "geometry-read-cell-surface" and (depth, morton) in _addresses([result.get("address")])
                    and type(result.get("scanned_count")) is int and result["scanned_count"] > 0)
            if leaf or descendant:
                links[call["id"]] = {"from": f"call:{source}", "region": {"depth": depth, "morton": morton},
                                     "observation": "leaf_surface" if leaf else "descendant_cell"}
                if descendant:
                    links[call["id"]]["child"] = {"depth": descendant[0], "morton": descendant[1]}
                break
        ended = _time(call.get("finished_at"))
        if ended:
            for depth, morton in returned:
                # The root alone cannot establish that a spatial branch was chosen.
                if depth:
                    previous.setdefault((*scope, depth, morton), []).append((ended, call["id"]))
    return links
