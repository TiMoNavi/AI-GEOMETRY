"""Immutable surface snapshots on a fixed root grid, with lazy brick replacement.

An unobserved leaf is unknown, even where no source triangle was seen. A boundary
leaf stores every intersecting face ID and six outward-rounded byte coordinates.
Only the source triangles inside the fixed root are indexed. Closed cell boxes
intentionally give shared planes, edges and vertices to both neighbouring cells.
"""

from collections import defaultdict
from dataclasses import dataclass
from fractions import Fraction
from itertools import product
from math import ceil, floor
from types import MappingProxyType

from experiments.cube_kernel.surface_extent import SurfaceExtent, build_extent


def _point(values):
    p = tuple(Fraction(v) for v in values)
    if len(p) != 3:
        raise ValueError("expected three coordinates")
    return p


def _face_id(value):
    if type(value) is not int or not 0 <= value < 2**32:
        raise ValueError("face ID must be a uint32")


def _triangle(vertices):
    result = tuple(_point(v) for v in vertices)
    if len(result) != 3:
        raise ValueError("expected three triangle vertices")
    return result


@dataclass(frozen=True, slots=True)
class Grid:
    origin: tuple = (0, 0, 0)
    size: Fraction = 16
    depth: int = 4
    brick_bits: int = 2

    def __post_init__(self):
        object.__setattr__(self, "origin", _point(self.origin))
        object.__setattr__(self, "size", Fraction(self.size))
        if (self.size <= 0 or type(self.depth) is not int or type(self.brick_bits) is not int
                or not 0 <= self.brick_bits <= self.depth <= 10):
            raise ValueError("requires positive size and 0 <= brick_bits <= depth <= 10")

    @property
    def width(self):
        return self.size / (1 << self.depth)

    @property
    def brick_depth(self):
        return self.depth - self.brick_bits

    def box(self, xyz):
        low = tuple(v + i * self.width for i, v in zip(xyz, self.origin))
        return low, tuple(v + self.width for v in low)

    def brick_key(self, xyz):
        key = 0
        for bit in reversed(range(self.brick_bits, self.depth)):
            octant = sum(((coord >> bit) & 1) << axis for axis, coord in enumerate(xyz))
            key = (key << 3) | octant
        return key

    def candidate_cells(self, triangle):
        # A triangle exactly on a grid line can intersect the cell below as well.
        ranges = []
        width = self.width
        for axis, origin in enumerate(self.origin):
            coords = [v[axis] for v in triangle]
            low = max(0, ceil((min(coords) - origin) / width) - 1)
            high = min((1 << self.depth) - 1, floor((max(coords) - origin) / width))
            ranges.append(range(low, high + 1))
        return product(*ranges)


@dataclass(frozen=True, slots=True)
class Leaf:
    state: str
    face_ids: tuple
    codes: bytes


@dataclass(frozen=True, slots=True)
class Summary:
    boundary_count: int
    state_mask: int


_UNKNOWN = Leaf("unknown", (), b"")
_NO_SURFACE = Summary(0, 8)


@dataclass(slots=True)
class Stats:
    changed_faces: int = 0
    old_aabb_candidates: int = 0
    triangle_cell_clips: int = 0
    dirty_cells: int = 0
    dirty_bricks: int = 0
    rewritten_bricks: int = 0
    visited_summaries: int = 0
    changed_summaries: int = 0
    logical_brick_payload_bytes: int = 0


def _leaf(fragments):
    """Component extrema of exact per-face encodings give the union encoding."""
    ordered = tuple(sorted(fragments))
    if not ordered:
        return _UNKNOWN
    codes = [fragments[face] for face in ordered]
    merged = bytes((max(col) if i % 2 else min(col)) for i, col in enumerate(zip(*codes)))
    return Leaf("boundary", ordered, merged)


def _publish(grid, triangles, bricks, ancestors, writes, stats):
    # Count a portable sparse-brick payload model: uint32 XYZ-Morton local slot,
    # uint32 posting count, 6 extent bytes and uint32 per face. Excludes maps,
    # triangles, directory/deletion records and Python allocation.
    keys = set(writes)
    old_bricks = bricks
    bricks = dict(bricks)
    for key, updates in writes.items():
        cells = dict(old_bricks.get(key, {}))
        for xyz, leaf in updates.items():
            if leaf == _UNKNOWN:
                cells.pop(xyz, None)
            else:
                cells[xyz] = leaf
        if cells == old_bricks.get(key, {}):
            continue
        stats.rewritten_bricks += 1
        if cells:
            bricks[key] = MappingProxyType(cells)
            stats.logical_brick_payload_bytes += sum(14 + 4 * len(v.face_ids) for v in cells.values())
        else:
            bricks.pop(key, None)
    stats.dirty_bricks = len(keys)
    ancestors = dict(ancestors)
    for depth in range(grid.brick_depth, -1, -1):
        for key in keys:
            stats.visited_summaries += 1
            if depth == grid.brick_depth:
                count = len(bricks.get(key, {}))
            else:
                count = sum(ancestors.get((depth + 1, key * 8 + i), _NO_SURFACE).boundary_count
                            for i in range(8))
            cover = 1 << (3 * (grid.depth - depth))
            mask = (4 if count else 0) | (8 if count < cover else 0)
            value = Summary(count, mask)
            if value != ancestors.get((depth, key), _NO_SURFACE):
                stats.changed_summaries += 1
                if count:
                    ancestors[depth, key] = value
                else:
                    ancestors.pop((depth, key), None)
        keys = {k >> 3 for k in keys}
    return Snapshot(grid, MappingProxyType(triangles), MappingProxyType(bricks),
                    MappingProxyType(ancestors)), stats


def _fragments(grid, triangle, stats):
    for xyz in grid.candidate_cells(triangle):
        stats.triangle_cell_clips += 1
        codes = build_extent(grid.box(xyz), (triangle,), complete=True).codes
        if codes:
            yield xyz, codes


@dataclass(frozen=True, slots=True)
class Snapshot:
    grid: Grid
    triangles: MappingProxyType
    bricks: MappingProxyType
    ancestors: MappingProxyType

    @classmethod
    def build(cls, grid, triangles):
        faces = {}
        active = defaultdict(dict)
        stats = Stats(changed_faces=len(triangles))
        for face_id, raw in triangles.items():
            _face_id(face_id)
            tri = faces[face_id] = _triangle(raw)
            for xyz, codes in _fragments(grid, tri, stats):
                active[xyz][face_id] = codes
        writes = defaultdict(dict)
        for xyz, fragments in active.items():
            writes[grid.brick_key(xyz)][xyz] = _leaf(fragments)
        stats.dirty_cells = len(active)
        return _publish(grid, faces, {}, {}, writes, stats)

    def leaf(self, xyz):
        xyz = tuple(xyz)
        if len(xyz) != 3 or any(type(v) is not int or not 0 <= v < 1 << self.grid.depth for v in xyz):
            raise ValueError("cell outside grid")
        return self.bricks.get(self.grid.brick_key(xyz), {}).get(xyz, _UNKNOWN)

    def summary(self, depth, morton):
        if (type(depth) is not int or not 0 <= depth <= self.grid.brick_depth or
                type(morton) is not int or not 0 <= morton < 1 << (3 * depth)):
            raise ValueError("invalid upper-tree address")
        return self.ancestors.get((depth, morton), _NO_SURFACE)

    def query_plane(self, axis, position):
        if type(axis) is not int or not 0 <= axis < 3:
            raise ValueError("axis must be 0, 1, or 2")
        position = Fraction(position)
        return frozenset(xyz for cells in self.bricks.values() for xyz, leaf in cells.items()
                         if not SurfaceExtent(leaf.codes).excludes_axis_plane(self.grid.box(xyz), axis, position))

    def edit(self, changes):
        faces = dict(self.triangles)
        changed = set()
        dirty = set()
        added = defaultdict(dict)
        stats = Stats()
        for face_id, raw in changes.items():
            _face_id(face_id)
            old = self.triangles.get(face_id)
            new = _triangle(raw) if raw is not None else None
            if old == new:
                continue
            changed.add(face_id)
            if old is not None:
                for xyz in self.grid.candidate_cells(old):
                    stats.old_aabb_candidates += 1
                    if face_id in self.leaf(xyz).face_ids:
                        dirty.add(xyz)
                del faces[face_id]
            if new is not None:
                faces[face_id] = new
                for xyz, codes in _fragments(self.grid, new, stats):
                    added[xyz][face_id] = codes
                    dirty.add(xyz)
        if not changed:
            return self, stats
        writes = defaultdict(dict)
        for xyz in dirty:
            fragments = added.get(xyz, {}).copy()
            for face_id in self.leaf(xyz).face_ids:
                if face_id not in changed:
                    stats.triangle_cell_clips += 1
                    fragments[face_id] = build_extent(self.grid.box(xyz), (faces[face_id],), complete=True).codes
            writes[self.grid.brick_key(xyz)][xyz] = _leaf(fragments)
        stats.dirty_cells, stats.changed_faces = len(dirty), len(changed)
        return _publish(self.grid, faces, self.bricks, self.ancestors, writes, stats)
