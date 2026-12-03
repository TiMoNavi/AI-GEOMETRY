"""Versioned 4x4x4 terminal octree pages in local Morton order."""

from collections import defaultdict
from struct import Struct
from zlib import crc32

from ...core.errors import WorldError
from .voxel_assets import MAX_SURFACE_REFS_PER_ASSET, MAX_TRIANGLES


_MAGIC = b"BR4\x01"
_U32 = Struct("<I")
_POSTING = Struct("<BI")  # local slot, number of uint32 face IDs
_STATES = ("empty", "solid", "boundary", "unknown")
_SLOTS = 8 + 64
_MASKS = 1 + 8
_STATE_BYTES = _SLOTS // 4
_HEADER = len(_MAGIC) + _U32.size
_MAX_SIZE = _HEADER + _MASKS + _STATE_BYTES + _SLOTS * _POSTING.size + 4 * MAX_SURFACE_REFS_PER_ASSET


def _encode(root_mask, children):
    masks = bytearray(_MASKS)
    masks[0] = root_mask
    present = bytearray(_MASKS)
    states = bytearray(_STATE_BYTES)
    postings = bytearray()
    for slot, node in sorted(children, key=lambda item: item[0]):
        parent = 0 if slot < 8 else 1 + (slot - 8) // 8
        bit = 1 << (slot % 8)
        if present[parent] & bit:
            raise WorldError("duplicate node in brick page")
        present[parent] |= bit
        if "child_mask" in node:
            if slot >= 8 or not 1 <= node["child_mask"] <= 255:
                raise WorldError("invalid branch in brick page")
            masks[slot + 1] = node["child_mask"]
        else:
            states[slot // 4] |= _STATES.index(node["state"]) << (2 * (slot % 4))
            refs = node.get("surface_refs")
            if refs is not None:
                postings.extend(_POSTING.pack(slot, len(refs)))
                postings.extend(Struct(f"<{len(refs)}I").pack(*refs))
    if present != masks:
        raise WorldError("brick page disagrees with octree child mask")
    body = masks + states + postings
    return _MAGIC + _U32.pack(crc32(body)) + body


def iter_brick_pages(tree):
    """Group a validated, expanded tree's last two levels under every branch at the cut."""
    depth = tree["max_depth"] - 2
    if depth < 0:
        return
    roots = {}
    groups = defaultdict(list)
    for node in tree["nodes"]:
        level, code = node["depth"] - depth, node["morton"]
        if level == 0 and "child_mask" in node:
            roots[code] = node["child_mask"]
        elif level in (1, 2):
            slot = code % 8 if level == 1 else 8 + code % 64
            groups[code >> (3 * level)].append((slot, node))
    if groups.keys() != roots.keys():
        raise WorldError("missing root or children in brick page")
    for code in sorted(roots):
        yield depth, code, _encode(roots[code], groups[code])


def decode_brick_page(payload):
    """Keep face IDs in packed storage; only requested lists are materialized."""
    if (not isinstance(payload, bytes) or not _HEADER + _MASKS + _STATE_BYTES <= len(payload) <= _MAX_SIZE
            or not payload.startswith(_MAGIC)):
        raise WorldError("invalid brick page format or length")
    body = memoryview(payload)[_HEADER:]
    if _U32.unpack_from(payload, len(_MAGIC))[0] != crc32(body):
        raise WorldError("invalid brick page checksum")
    masks = body[:_MASKS]
    states = body[_MASKS:_MASKS + _STATE_BYTES]
    if masks[0] == 0 or any(mask and not (masks[0] & (1 << i)) for i, mask in enumerate(masks[1:])):
        raise WorldError("invalid brick page topology")
    postings = {}
    offset = _MASKS + _STATE_BYTES
    last_slot = -1
    total = 0
    while offset < len(body):
        if len(body) - offset < _POSTING.size:
            raise WorldError("incomplete brick page face header")
        slot, count = _POSTING.unpack_from(body, offset)
        offset += _POSTING.size
        end = offset + count * _U32.size
        total += count
        if (not last_slot < slot < _SLOTS or not 0 < count <= MAX_TRIANGLES
                or end > len(body) or total > MAX_SURFACE_REFS_PER_ASSET):
            raise WorldError("invalid brick page face list")
        parent = 0 if slot < 8 else 1 + (slot - 8) // 8
        state = (states[slot // 4] >> (2 * (slot % 4))) & 3
        if (not masks[parent] & (1 << (slot % 8)) or (slot < 8 and masks[slot + 1])
                or _STATES[state] != "boundary"):
            raise WorldError("brick page face list requires a boundary leaf")
        postings[slot] = body[offset:end]
        last_slot, offset = slot, end
    return masks, states, postings


def brick_node(page, levels, morton, include_surface):
    """Read a descendant using its absolute Morton code, retaining explicit default leaves."""
    masks, states, postings = page
    if levels == 1:
        slot = morton % 8
        parent = 0
    elif levels == 2:
        slot = 8 + morton % 64
        parent = 1 + (morton // 8) % 8
    else:
        return None
    if not masks[parent] & (1 << (morton % 8)):
        return None
    if levels == 1 and masks[slot + 1]:
        return {"child_mask": masks[slot + 1]}
    result = {"state": _STATES[(states[slot // 4] >> (2 * (slot % 4))) & 3]}
    if include_surface and slot in postings:
        result["surface_refs"] = [value for value, in _U32.iter_unpack(postings[slot])]
    return result
