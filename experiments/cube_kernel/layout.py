"""Immutable, per-asset sparse octree with ranked children and source-face postings.

Leaf states describe material eligibility. A boundary's face IDs are candidates
in the named asset/part. A cell with no IDs makes no sub-cell surface claim.
Build-time dictionaries are discarded once the flat topology is constructed.
"""

from array import array
from bisect import bisect_left
from dataclasses import dataclass, field
import math


_BITS = {"empty": 1, "solid": 2, "boundary": 4, "unknown": 8}
_NAMES = {bit: name for name, bit in _BITS.items()}
_SETS = tuple(frozenset(name for name, bit in _BITS.items() if bit & mask)
              for mask in range(16))


@dataclass(frozen=True, slots=True)
class Leaf:
    depth: int
    morton: int
    state: str
    face_ids: tuple = ()


@dataclass(frozen=True, slots=True)
class Cell:
    depth: int
    morton: int
    slot: int
    _owner: object = field(repr=False)


def _address(depth, morton, limit):
    if type(depth) is not int or not 0 <= depth <= limit:
        raise ValueError("depth outside the tree")
    if type(morton) is not int or not 0 <= morton < (1 << (depth * 3)):
        raise ValueError("Morton address outside this depth")


def _readonly_u32(values):
    items = array("I", values)
    if items.itemsize != 4:
        raise RuntimeError("this layout requires four-byte unsigned integers")
    return memoryview(items.tobytes()).cast("I")


@dataclass(frozen=True, slots=True)
class PackedTree:
    asset_ref: str
    part_id: str
    origin_m: tuple
    root_size_m: float
    max_depth: int
    default_state: str
    _masks: bytes = field(repr=False)
    _summaries: bytes = field(repr=False)
    _bases: memoryview = field(repr=False)
    _face_slots: memoryview = field(repr=False)
    _face_offsets: memoryview = field(repr=False)
    _faces: memoryview = field(repr=False)
    _scope: object = field(default_factory=object, repr=False)

    @classmethod
    def from_leaves(cls, leaves, *, origin_m, root_size_m, max_depth, default_state,
                    asset_ref, part_id):
        """Build from disjoint, possibly coarse leaves; omitted space inherits default_state."""
        if type(max_depth) is not int or not 0 <= max_depth <= 21:
            raise ValueError("supported depths are 0 through 21")
        if default_state not in ("empty", "unknown"):
            raise ValueError("a default must be empty or unknown")
        if not all(isinstance(value, str) and value for value in (asset_ref, part_id)):
            raise ValueError("an immutable asset reference and part ID are required")
        origin = tuple(float(v) for v in origin_m)
        width = float(root_size_m)
        if (len(origin) != 3 or not math.isfinite(width) or width <= 0 or
                any(not math.isfinite(v) or not math.isfinite(v + width) for v in origin)):
            raise ValueError("invalid root cube")
        # First preserve every supplied address (including default leaves) to detect overlap.
        levels = [{} for _ in range(max_depth + 1)]
        for leaf in leaves:
            _address(leaf.depth, leaf.morton, max_depth)
            if leaf.state not in _BITS or leaf.morton in levels[leaf.depth]:
                raise ValueError("invalid or duplicate leaf")
            faces = tuple(leaf.face_ids)
            if faces and leaf.state != "boundary":
                raise ValueError("only boundary leaves carry source-face IDs")
            if any(type(v) is not int or not 0 <= v < 2**32 for v in faces):
                raise ValueError("face IDs must be unsigned 32-bit integers")
            levels[leaf.depth][leaf.morton] = (_BITS[leaf.state], 0, tuple(sorted(set(faces))))

        default = _BITS[default_state]
        for depth in range(max_depth, 0, -1):
            layer = levels[depth]
            for parent in sorted({key >> 3 for key in layer}):
                if parent in levels[depth - 1]:
                    raise ValueError("a supplied leaf overlaps descendants")
                summary, mask = 0, 0
                for octant in range(8):
                    child = (parent << 3) | octant
                    child_state = layer[child][0] if child in layer else default
                    summary |= child_state
                    if child_state != default:
                        mask |= 1 << octant
                # Even eight boundary labels do not specify where individual faces occur.
                if summary in (_BITS["empty"], _BITS["solid"], _BITS["unknown"]):
                    mask = 0
                levels[depth - 1][parent] = (summary, mask, ())
        levels[0].setdefault(0, (default, 0, ()))

        masks, summaries = bytearray(), bytearray()
        bases, face_slots, face_offsets, faces = [], [], [0], []
        addresses = [(0, 0)]
        for slot, (depth, key) in enumerate(addresses):
            summary, mask, refs = levels[depth][key]
            masks.append(mask)
            summaries.append(summary)
            bases.append(len(addresses) if mask else 0)
            addresses.extend((depth + 1, (key << 3) | octant)
                             for octant in range(8) if mask & (1 << octant))
            if refs:
                face_slots.append(slot)
                faces.extend(refs)
                face_offsets.append(len(faces))
        return cls(asset_ref, part_id, origin, width, max_depth, default_state,
                   bytes(masks), bytes(summaries), _readonly_u32(bases), _readonly_u32(face_slots),
                   _readonly_u32(face_offsets), _readonly_u32(faces))

    @classmethod
    def from_logical_tree(cls, header, read_node, *, asset_ref, part_id):
        """Read the logical octree, including compressed blocks; caller enables source refs."""
        def leaves():
            pending = [(0, 0)]
            while pending:
                depth, key = pending.pop()
                record = read_node(depth, key)
                if record is None:
                    raise ValueError(f"declared node {(depth, key)} missing from logical reader")
                if "state" in record:
                    yield Leaf(depth, key, record["state"], record.get("surface_refs", ()))
                    continue
                mask = record["child_mask"]
                if (type(mask) is not int or not 0 <= mask <= 255 or
                        depth >= header["max_depth"]):
                    raise ValueError("invalid branch in logical reader")
                pending.extend((depth + 1, key * 8 + octant)
                               for octant in range(8) if mask & (1 << octant))
        return cls.from_leaves(leaves(), origin_m=header["origin_m"], root_size_m=header["root_size_m"],
                               max_depth=header["max_depth"], default_state=header["default_leaf_state"],
                               asset_ref=asset_ref, part_id=part_id)

    @property
    def root(self):
        return Cell(0, 0, 0, self._scope)

    def _slot(self, cell):
        if cell._owner is not self._scope:
            raise ValueError("cell belongs to a different tree instance")
        return cell.slot

    def state(self, cell):
        slot = self._slot(cell)
        if slot < 0:
            return self.default_state
        return "branch" if self._masks[slot] else _NAMES[self._summaries[slot]]

    def states(self, cell):
        slot = self._slot(cell)
        return _SETS[_BITS[self.default_state] if slot < 0 else self._summaries[slot]]

    def _child(self, cell, octant):
        bit = 1 << octant
        mask = self._masks[cell.slot]
        slot = self._bases[cell.slot] + (mask & (bit - 1)).bit_count() if mask & bit else -1
        return Cell(cell.depth + 1, cell.morton * 8 + octant, slot, self._scope)

    def children(self, cell):
        if self.state(cell) != "branch":
            return ()
        return tuple(self._child(cell, i) for i in range(8))

    def resolve(self, depth, morton):
        _address(depth, morton, self.max_depth)
        cell = self.root
        while cell.depth < depth and self.state(cell) == "branch":
            shift = 3 * (depth - cell.depth - 1)
            cell = self._child(cell, (morton >> shift) & 7)
        return cell

    def face_ids(self, cell):
        slot = self._slot(cell)
        i = bisect_left(self._face_slots, slot)
        if i == len(self._face_slots) or self._face_slots[i] != slot:
            return ()
        return tuple(self._faces[self._face_offsets[i]:self._face_offsets[i + 1]])

    def bounds(self, cell):
        """Part-local AABB from the root; adjacent coarse/fine leaves share endpoints."""
        self._slot(cell)
        size = math.ldexp(self.root_size_m, -cell.depth)
        indices = [sum(((cell.morton >> (3 * k + axis)) & 1) << k for k in range(cell.depth))
                   for axis in range(3)]
        return tuple(tuple(origin + (i + end) * size for origin, i in zip(self.origin_m, indices))
                     for end in (0, 1))

    def stats(self):
        """Payload buffer lengths only; excludes build temporaries and Python object overhead."""
        return {"explicit_nodes": len(self._masks), "branches": sum(bool(v) for v in self._masks),
                "leaf_postings": len(self._face_slots), "face_id_count": len(self._faces),
                "packed_topology_bytes": len(self._masks) + len(self._summaries) + self._bases.nbytes,
                "packed_face_bytes": self._face_slots.nbytes + self._face_offsets.nbytes + self._faces.nbytes}
