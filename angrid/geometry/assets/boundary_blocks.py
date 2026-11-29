"""Lossless, independently addressable pages for finely sampled curved boundaries."""

from base64 import b64decode, b64encode
import json
import zlib

from ...core.errors import WorldError
from .voxel_assets import MAX_OCTREE_DEPTH, MAX_SURFACE_REFS_PER_ASSET, MAX_TOTAL_VOXELS, MAX_TRIANGLES


# Two octree levels per page. Even with no reusable cache, a point query
# decodes at most 8 + 64 addresses from the requested region.
MAX_PAGE_BYTES = 64 * 1024
NODE_LIMIT = MAX_TOTAL_VOXELS * (MAX_OCTREE_DEPTH + 1)


def encode_boundary_blocks(tree):
    depth = tree["max_depth"] - 2
    if depth < 0 or "boundary_blocks" in tree:
        return tree
    nodes = tree["nodes"]
    keys = [(n["depth"], n["morton"]) for n in nodes]
    if any(a >= b for a, b in zip(keys, keys[1:])):
        return tree  # The canonical node order participates in the asset digest.
    roots = {key for d, key in keys if d == depth}
    # Planar blocks already encode complete subtrees. Keep both indexes disjoint.
    for block in tree.get("planar_blocks", ()):
        if block["depth"] >= depth:
            roots.discard(block["morton"] >> (3 * (block["depth"] - depth)))
    groups = {}
    for node in nodes:
        levels = node["depth"] - depth
        if levels not in (1, 2):
            continue
        root = node["morton"] >> (3 * levels)
        if root in roots:
            groups.setdefault(root, []).append(node)
    blocks = []
    packed = set()
    for root, children in groups.items():
        if len(children) < 8 or not any(n.get("surface_refs") for n in children):
            continue
        values = [None] * 72
        for node in children:
            if node.keys() - {"depth", "morton", "child_mask", "state", "surface_refs"}:
                break
            idx = node["morton"] % 8 if node["depth"] == depth + 1 else 8 + node["morton"] % 64
            if "child_mask" in node:
                values[idx] = node["child_mask"]
            elif "surface_refs" in node:
                values[idx] = node["surface_refs"]
            else:
                values[idx] = node["state"]
        else:
            payload = json.dumps(values, separators=(",", ":")).encode("ascii")
            if len(payload) <= MAX_PAGE_BYTES:
                packed.add(root)
                blocks.append({"depth": depth, "morton": root,
                               "data": b64encode(zlib.compress(payload, 1)).decode("ascii")})
    if not packed:
        return tree
    kept = [n for n in nodes if n["depth"] <= depth
            or n["morton"] >> (3 * (n["depth"] - depth)) not in packed]
    return {**tree, "nodes": kept, "boundary_blocks": blocks}


def decode_page(data):
    if not isinstance(data, str) or len(data) > 2 * MAX_PAGE_BYTES:
        raise WorldError("invalid boundary block size")
    try:
        reader = zlib.decompressobj()
        raw = reader.decompress(b64decode(data, validate=True), MAX_PAGE_BYTES + 1)
        if len(raw) > MAX_PAGE_BYTES or not reader.eof or reader.unused_data:
            raise WorldError("invalid boundary block payload")
        page = json.loads(raw)
    except (ValueError, RecursionError, zlib.error) as exc:
        raise WorldError("invalid boundary block encoding") from exc
    if not isinstance(page, list) or len(page) != 72:
        raise WorldError("invalid boundary block address table")
    return page


def page_node(page, levels, morton, include_surface):
    if levels not in (1, 2):
        return None
    value = page[morton % 8 if levels == 1 else 8 + morton % 64]
    if value is None:
        return None
    if type(value) is int:
        return {"child_mask": value}
    if isinstance(value, list):
        return {"state": "boundary", "surface_refs": list(value)} if include_surface else {"state": "boundary"}
    return {"state": value}


def expand_boundary_blocks(tree):
    if "boundary_blocks" not in tree:
        return tree
    depth = tree.get("max_depth")
    blocks, nodes = tree["boundary_blocks"], tree.get("nodes")
    if (type(depth) is not int or not 2 <= depth <= MAX_OCTREE_DEPTH or not isinstance(nodes, list)
            or not isinstance(blocks, list) or not 0 < len(blocks) <= len(nodes) <= NODE_LIMIT):
        raise WorldError("invalid boundary block table")
    depth -= 2
    by_key = {}
    for node in nodes:
        if not isinstance(node, dict) or type(node.get("depth")) is not int or type(node.get("morton")) is not int:
            raise WorldError("invalid stored node in boundary block tree")
        by_key[node["depth"], node["morton"]] = node
    if len(by_key) != len(nodes):
        raise WorldError("duplicate stored node in boundary block tree")
    seen = set()
    count_refs = 0
    for block in blocks:
        if not isinstance(block, dict) or set(block) != {"depth", "morton", "data"}:
            raise WorldError("invalid boundary block")
        root = block["morton"]
        if (type(block["depth"]) is not int or block["depth"] != depth or type(root) is not int
                or not 0 <= root < 1 << (3 * depth) or root in seen):
            raise WorldError("invalid boundary block root")
        seen.add(root)
        parent = by_key.get((depth, root), {})
        if type(parent.get("child_mask")) is not int:
            raise WorldError("missing boundary block root")
        page = decode_page(block["data"])
        for index, value in enumerate(page):
            level = 1 if index < 8 else 2
            key = root * 8 + index if level == 1 else root * 64 + index - 8
            mask = parent["child_mask"] if level == 1 else page[(index - 8) // 8]
            present = type(mask) is int and bool(mask & (1 << (key % 8)))
            if present != (value is not None):
                raise WorldError("boundary block topology differs from its parent")
            if not present:
                continue
            if isinstance(value, list):
                if (not value or any(type(ref) is not int or not 0 <= ref < MAX_TRIANGLES for ref in value)
                        or value != sorted(set(value))):
                    raise WorldError("invalid boundary block face references")
                count_refs += len(value)
            elif type(value) is int:
                if level == 2 or not 0 < value < 256:
                    raise WorldError("invalid boundary block child mask")
            elif value not in ("boundary", "empty", "unknown", "solid"):
                raise WorldError("invalid boundary block state")
            addr = depth + level, key
            if addr in by_key or len(by_key) >= NODE_LIMIT or count_refs > MAX_SURFACE_REFS_PER_ASSET:
                raise WorldError("overlapping or oversized boundary block")
            by_key[addr] = {"depth": addr[0], "morton": key, **page_node(page, level, key, True)}
    result = {k: v for k, v in tree.items() if k != "boundary_blocks"}
    result["nodes"] = [by_key[k] for k in sorted(by_key)]
    return result
