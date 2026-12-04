"""Sparse ranked upper levels with a fixed 4^3 or 8^3 brick under each mixed tile."""

from dataclasses import dataclass, field

from .layout import Cell, PackedTree, _BITS, _NAMES, _SETS, _readonly_u32


@dataclass(frozen=True, slots=True, kw_only=True)
class HybridTree(PackedTree):
    """Brick cells are implicit heap addresses; no retained reference to the input tree."""

    brick_bits: int
    _cut: int = field(repr=False)
    _internal_count: int = field(repr=False)
    _stride: int = field(repr=False)
    _brick_summaries: bytes = field(repr=False)
    _brick_leaves: bytes = field(repr=False)

    @classmethod
    def from_leaves(cls, leaves, *, brick_bits=2, **kwargs):
        return cls.from_packed(PackedTree.from_leaves(leaves, **kwargs), brick_bits)

    @classmethod
    def from_logical_tree(cls, header, read_node, *, brick_bits=2, **kwargs):
        return cls.from_packed(PackedTree.from_logical_tree(header, read_node, **kwargs), brick_bits)

    @classmethod
    def from_packed(cls, tree, brick_bits=2):
        """Build a stand-alone immutable representation. Coarse leaves retain their extent."""
        if type(brick_bits) is not int or brick_bits not in (2, 3):
            raise ValueError("brick_bits must be 2 or 3")
        cut = max(0, tree.max_depth - brick_bits)
        finest_count = 8 ** (tree.max_depth - cut)
        internal_count = (finest_count - 1) // 7
        stride = internal_count + finest_count
        upper, brick_roots = [tree.root], []
        masks, summaries = bytearray(), bytearray()
        bases, postings = [], []
        for slot, node in enumerate(upper):
            state = tree.state(node)
            summaries.append(sum(_BITS[v] for v in tree.states(node)))
            if state == "branch" and node.depth == cut:
                masks.append(255)
                bases.append(len(brick_roots))
                brick_roots.append(node)
            elif state == "branch":
                children = tree.children(node)
                mask = sum(1 << i for i, child in enumerate(children)
                           if tree.states(child) != {tree.default_state})
                masks.append(mask)
                bases.append(len(upper))
                upper.extend(child for i, child in enumerate(children) if mask & (1 << i))
            else:
                masks.append(0)
                bases.append(0)
                refs = tree.face_ids(node)
                if refs:
                    postings.append((slot, refs))

        # Shallow interior nodes store a four-state mask plus an explicit split
        # bit. This preserves a real coarse boundary leaf even inside a brick.
        internals = bytearray(len(brick_roots) * internal_count)
        leaves = bytearray(len(brick_roots) * finest_count // 4)
        for brick, node in enumerate(brick_roots):
            pending = [(0, node)]
            while pending:
                local, cell = pending.pop()
                state = tree.state(cell)
                if local < internal_count:
                    index = brick * internal_count + local
                    internals[index] = sum(_BITS[s] for s in tree.states(cell))
                    if state == "branch":
                        internals[index] |= 16
                        pending.extend((local * 8 + octant + 1, child)
                                       for octant, child in enumerate(tree.children(cell)))
                else:
                    index = brick * finest_count + local - internal_count
                    code = _BITS[state].bit_length() - 1
                    leaves[index // 4] |= code << (2 * (index % 4))
                refs = tree.face_ids(cell)
                if refs:
                    postings.append((len(upper) + brick * stride + local, refs))
        ids, slots, offsets = [], [], [0]
        for slot, refs in sorted(postings):
            slots.append(slot)
            ids.extend(refs)
            offsets.append(len(ids))
        return cls(tree.asset_ref, tree.part_id, tree.origin_m, tree.root_size_m, tree.max_depth,
                   tree.default_state, bytes(masks), bytes(summaries), _readonly_u32(bases),
                   _readonly_u32(slots), _readonly_u32(offsets), _readonly_u32(ids),
                   brick_bits=brick_bits, _cut=cut, _internal_count=internal_count, _stride=stride,
                   _brick_summaries=bytes(internals), _brick_leaves=bytes(leaves))

    def _brick_code(self, slot):
        brick, local = divmod(slot - len(self._masks), self._stride)
        if local < self._internal_count:
            return self._brick_summaries[brick * self._internal_count + local]
        index = brick * (self._stride - self._internal_count) + local - self._internal_count
        return 1 << ((self._brick_leaves[index // 4] >> (2 * (index % 4))) & 3)

    def state(self, cell):
        slot = self._slot(cell)
        if slot < len(self._masks):
            return PackedTree.state(self, cell)
        code = self._brick_code(slot)
        return "branch" if code & 16 else _NAMES[code]

    def states(self, cell):
        slot = self._slot(cell)
        if slot < len(self._masks):
            return PackedTree.states(self, cell)
        return _SETS[self._brick_code(slot) & 15]

    def _child(self, cell, octant):
        if cell.depth < self._cut:
            return PackedTree._child(self, cell, octant)
        if cell.depth == self._cut:
            brick, local = self._bases[cell.slot], 0
        else:
            brick, local = divmod(cell.slot - len(self._masks), self._stride)
        slot = len(self._masks) + brick * self._stride + local * 8 + octant + 1
        return Cell(cell.depth + 1, cell.morton * 8 + octant, slot, self._scope)

    def stats(self):
        """Count upper-tree, brick-index, finest-state and face-CSR buffers once each."""
        upper_bytes = len(self._masks) + len(self._summaries) + self._bases.nbytes
        index_bytes = len(self._brick_summaries)
        state_bytes = len(self._brick_leaves)
        face_bytes = self._face_slots.nbytes + self._face_offsets.nbytes + self._faces.nbytes
        topology = upper_bytes + index_bytes + state_bytes
        return {"upper_nodes": len(self._masks), "upper_topology_bytes": upper_bytes,
                "bricks": index_bytes // self._internal_count if self._internal_count else 0,
                "brick_bits": self.brick_bits, "brick_index_bytes": index_bytes,
                "brick_state_bytes": state_bytes, "packed_topology_bytes": topology,
                "leaf_postings": len(self._face_slots), "face_id_count": len(self._faces),
                "packed_face_bytes": face_bytes, "total_buffer_bytes": topology + face_bytes}
