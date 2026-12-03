"""Ranked sparse upper levels and fixed shallow octree bricks, preserving explicit nodes."""

from array import array
from bisect import bisect_left


STATES = ("empty", "solid", "boundary", "unknown")


class BrickTree:
    def __init__(self, tree, brick_bits=2):
        self.max_depth = tree["max_depth"]
        if type(self.max_depth) is not int or not 0 <= self.max_depth <= 17:
            raise ValueError("invalid octree depth")
        if type(brick_bits) is not int or brick_bits not in (0, 2, 3):
            raise ValueError("brick_bits must be 0, 2 or 3")
        self.cut = max(0, self.max_depth - brick_bits)
        self.interiors = (8 ** (self.max_depth - self.cut) - 1) // 7
        # Retain a two-bit state for every local slot, including possible coarse leaves.
        self.state_bytes = (8 * self.interiors + 1 + 3) // 4
        self.masks = bytearray()
        self.bases = array("I")
        self.brick_masks = bytearray()
        self.brick_states = bytearray()
        self.ref_keys, self.ref_offsets, self.refs = array("Q"), array("I", [0]), array("I")
        nodes = {(n["depth"], n["morton"]): n for n in tree["nodes"]}
        if len(nodes) != len(tree["nodes"]):
            raise ValueError("duplicate octree node")
        postings = []

        def take(depth, key):
            node = nodes.pop((depth, key), None)
            if node is None:
                raise ValueError("missing explicit octree node")
            if "state" in node:
                if "child_mask" in node or node["state"] not in STATES:
                    raise ValueError("invalid leaf state")
                if "surface_refs" in node:
                    refs = node["surface_refs"]
                    if (node["state"] != "boundary" or not isinstance(refs, (list, tuple))
                            or any(type(ref) is not int or not 0 <= ref < 2**32 for ref in refs)):
                        raise ValueError("invalid leaf face references")
                    postings.append(((1 << (3 * depth)) | key, refs))
                return 0, STATES.index(node["state"])
            mask = node.get("child_mask")
            if type(mask) is not int or not 0 < mask <= 255 or depth == self.max_depth:
                raise ValueError("invalid octree branch")
            return mask, 0

        def children(mask):
            return (octant for octant in range(8) if mask & (1 << octant))

        upper = [(0, 0)]
        bricks = 0
        for depth, key in upper:
            mask, state = take(depth, key)
            self.masks.append(mask)
            if not mask:
                self.bases.append(state)
            elif depth < self.cut:
                self.bases.append(len(upper))
                upper.extend((depth + 1, 8 * key + octant) for octant in children(mask))
            else:
                self.bases.append(bricks)
                masks = bytearray(self.interiors)
                masks[0] = mask
                states = bytearray(self.state_bytes)
                pending = [(depth + 1, key * 8 + i, 1 + i) for i in children(mask)]
                while pending:
                    level, code, slot = pending.pop()
                    child_mask, state = take(level, code)
                    if child_mask:
                        masks[slot] = child_mask
                        pending.extend((level + 1, code * 8 + i, slot * 8 + 1 + i) for i in children(child_mask))
                    else:
                        states[slot // 4] |= state << (2 * (slot % 4))
                self.brick_masks.extend(masks)
                self.brick_states.extend(states)
                bricks += 1
        if nodes:
            raise ValueError("unreachable octree nodes")
        for key, refs in sorted(postings):
            self.ref_keys.append(key)
            self.refs.extend(refs)
            self.ref_offsets.append(len(self.refs))
        self.stats = {"brick_bits": brick_bits, "bricks": bricks, "upper_nodes": len(upper),
                      "source_nodes": len(tree["nodes"]), "face_ids": len(self.refs),
                      "buffer_bytes": sum(memoryview(a).nbytes for a in (
                          self.masks, self.bases, self.brick_masks, self.brick_states, self.ref_keys,
                          self.ref_offsets, self.refs))}

    def read(self, depth, morton):
        if (type(depth) is not int or not 0 <= depth <= self.max_depth or
                type(morton) is not int or not 0 <= morton < 1 << (3 * depth)):
            raise ValueError("invalid octree address")
        slot = 0
        mask = self.masks[slot]
        for level in range(min(depth, self.cut)):
            octant = (morton >> (3 * (depth - level - 1))) & 7
            bit = 1 << octant
            if not mask & bit:
                return None
            slot = self.bases[slot] + (mask & (bit - 1)).bit_count()
            mask = self.masks[slot]
        value = self.bases[slot]
        if depth > self.cut:
            brick = value
            local = 0
            for level in range(self.cut, depth):
                octant = (morton >> (3 * (depth - level - 1))) & 7
                if not mask & (1 << octant):
                    return None
                local = local * 8 + octant + 1
                mask = self.brick_masks[brick * self.interiors + local] if local < self.interiors else 0
            value = (self.brick_states[brick * self.state_bytes + local // 4] >> (2 * (local % 4))) & 3
        if mask:
            return {"child_mask": mask}
        record = {"state": STATES[value]}
        if record["state"] == "boundary":
            key = (1 << (3 * depth)) | morton
            index = bisect_left(self.ref_keys, key)
            if index < len(self.ref_keys) and self.ref_keys[index] == key:
                record["surface_refs"] = self.refs[self.ref_offsets[index]:self.ref_offsets[index + 1]].tolist()
        return record
