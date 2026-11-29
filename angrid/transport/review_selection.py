"""Capture the exact cell addresses of bounded query selections before journal compaction."""

from itertools import islice

from ..geometry.assets.voxel_assets import MAX_OCTREE_DEPTH
from ..protocol.tools import TOOL_REGISTRY


MAX_SELECTION_ADDRESSES = 4096


def _selection_paths(schema, path=()):
    properties = schema.get("properties", {})
    if {"entity_id", "part_id", "regions"} <= properties.keys():
        yield path
    for key, child in properties.items():
        yield from _selection_paths(child, (*path, key))
    if "items" in schema:
        # All query arrays containing part selections have a schema maximum.
        yield from _selection_paths(schema["items"], (*path, schema.get("maxItems", 0)))


_QUERY_PATHS = {name: tuple(_selection_paths({"properties": tool.properties}))
                for name, tool in TOOL_REGISTRY.items() if tool.read_only}


def _at_path(value, steps, path=()):
    if not steps:
        if isinstance(value, dict) and isinstance(value.get("regions"), list):
            yield ".".join(path) or "selection", value
        return
    step, *rest = steps
    if isinstance(step, int):
        if isinstance(value, list):
            for index, member in enumerate(islice(value, step)):
                yield from _at_path(member, rest, (*path, str(index)))
    elif isinstance(value, dict) and step in value:
        yield from _at_path(value[step], rest, (*path, step))


def _address(row, depth_key="depth", morton_key="morton"):
    if isinstance(row, dict):
        depth, morton = row.get(depth_key), row.get(morton_key)
        if (type(depth) is int and 0 <= depth <= MAX_OCTREE_DEPTH
                and type(morton) is int and 0 <= morton < 1 << (3 * depth)):
            return [depth, morton]
    return None


def _selection_group(selection, path, source, budget, cells=None):
    identity = {key: selection[key] for key in ("entity_id", "part_id", "asset_ref") if key in selection}
    if (not {"entity_id", "part_id"} <= identity.keys()
            or any(not isinstance(value, str) or not 0 < len(value) <= 384 for value in identity.values())):
        return None
    regions = selection["regions"]
    addresses = []
    for index, region in enumerate(islice(regions, budget)):
        address = _address(region)
        if address is None:
            continue
        if source == "result":
            cell = cells[index] if isinstance(cells, list) and index < len(cells) else None
            evidence = _address(cell, "evidence_depth", "evidence_morton")
            depth, morton = address
            if (evidence and _address(cell) == address and evidence[0] <= depth
                    and morton >> (3 * (depth - evidence[0])) == evidence[1]):
                address.extend(evidence)
            else:
                address.extend((None, None))
        addresses.append(address)
    return {"source": source, "path": path, **identity, "total": len(regions),
            "omitted_count": len(regions) - len(addresses), "addresses": addresses}


def request_cell_selections(tool, args):
    groups = []
    budget = MAX_SELECTION_ADDRESSES
    for steps in _QUERY_PATHS.get(tool, ()) if isinstance(tool, str) else ():
        for path, selection in _at_path(args, steps):
            group = _selection_group(selection, path, "request", budget)
            if group is not None:
                groups.append(group)
                budget -= len(group["addresses"])
    return groups


def result_cell_selection(tool, result):
    if tool == "geometry-select-cells" and isinstance(result, dict):
        selection = result.get("selection")
        if isinstance(selection, dict) and isinstance(selection.get("regions"), list):
            return _selection_group(selection, "selection", "result", MAX_SELECTION_ADDRESSES, result.get("cells"))
    return None
