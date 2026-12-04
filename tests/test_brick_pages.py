from struct import pack
from zlib import crc32

import pytest

from angrid.core.errors import WorldError
from angrid.geometry.assets.brick_pages import brick_layout, brick_node, decode_brick_page


def iter_brick_pages(source):
    return brick_layout(source)[2]


def tree():
    return {"max_depth": 3, "nodes": [
        {"depth": 0, "morton": 0, "child_mask": 193},
        {"depth": 1, "morton": 0, "state": "empty"},
        {"depth": 1, "morton": 6, "child_mask": 1},
        {"depth": 1, "morton": 7, "child_mask": 151},
        {"depth": 2, "morton": 48, "state": "unknown"},
        {"depth": 2, "morton": 56, "state": "boundary"},
        {"depth": 2, "morton": 57, "child_mask": 161},
        {"depth": 2, "morton": 58, "state": "empty"},
        {"depth": 2, "morton": 60, "state": "boundary", "surface_refs": [1, 372, 65543]},
        {"depth": 2, "morton": 63, "state": "solid"},
        {"depth": 3, "morton": 456, "state": "solid"},
        {"depth": 3, "morton": 461, "state": "boundary", "surface_refs": [0, 65536]},
        {"depth": 3, "morton": 463, "state": "unknown"},
    ]}


def test_every_slot_matches_original_explicit_nodes_in_both_read_modes():
    source = tree()
    original = {(n["depth"], n["morton"]): {k: v for k, v in n.items() if k not in ("depth", "morton")}
                for n in source["nodes"]}
    pages = list(iter_brick_pages(source))
    assert [(d, root) for d, root, _ in pages] == [(1, 6), (1, 7)]
    for depth, root, payload in pages:
        page = decode_brick_page(payload)
        for levels in (1, 2):
            start = root * 8 ** levels
            for code in range(start, start + 8 ** levels):
                expected = original.get((depth + levels, code))
                actual = brick_node(page, levels, code, True)
                assert actual == expected
                if actual is not None and "surface_refs" in actual:
                    actual["surface_refs"].clear()
                    assert brick_node(page, levels, code, True) == expected
                compact = {k: v for k, v in expected.items() if k != "surface_refs"} if expected else None
                assert brick_node(page, levels, code, False) == compact


def test_reordering_and_shallow_trees():
    source = tree()
    assert list(iter_brick_pages(source)) == list(iter_brick_pages({**source, "nodes": source["nodes"][::-1]}))
    for depth in (0, 1, 2):
        assert list(iter_brick_pages({"max_depth": depth, "nodes": [{"depth": 0, "morton": 0, "state": "solid"}]})) == []
    source["nodes"].pop()
    with pytest.raises(WorldError, match="child mask"):
        list(iter_brick_pages(source))


def test_corrupt_or_unsupported_pages_are_rejected():
    _, _, data = list(iter_brick_pages(tree()))[-1]
    for bad in (b"", b"old!" + data[4:], data[:-1], data[:-1] + bytes([data[-1] ^ 2])):
        with pytest.raises(WorldError):
            decode_brick_page(bad)
    # Present an internally consistent checksum for a missing tail of a posting.
    truncated = data[8:-1]
    with pytest.raises(WorldError, match="face list"):
        decode_brick_page(data[:4] + pack("<I", crc32(truncated)) + truncated)
