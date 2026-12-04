"""Build lazy source-surface regions from entities and voxel asset indexes."""

from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache

from ...core.errors import WorldError
from ..spatial.oriented_box import BoxFrame, cube_bounds, oriented_cube
from .adaptive import IndexedAsset, octree_parts
from .voxel_assets import _cell_bounds, _coverage, validate_voxel_asset


@dataclass
class _Region:
    bounds: tuple
    address: dict
    inspect: object  # returns (children, source face IDs)
    triangle: object = None
    box: object = None


def _cube_surface(world, entity):
    size = Fraction(world["cell_size_m"])
    bounds = cube_bounds(size, entity)
    frame = BoxFrame(entity)
    faces = []
    for axis in range(3):
        for side in (0, 1):
            corners = []
            for u, v in ((0, 0), (1, 0), (1, 1), (0, 1)):
                bits = [0, 0, 0]
                bits[axis], bits[(axis + 1) % 3], bits[(axis + 2) % 3] = side, u, v
                local = tuple((cell + bit) * size for cell, bit in zip(entity["local_cell"], bits))
                corners.append(frame.point(local))
            faces.extend([(corners[0], corners[1], corners[2]), (corners[0], corners[2], corners[3])])
    return _Region(bounds, {"entity_id": entity["id"], "part_id": None},
                   lambda: ((), range(12)), faces.__getitem__, oriented_cube(size, entity))


def _part_root(entity, part, tree, read, load_mesh, read_faces=None):
    frame = BoxFrame(entity)

    @lru_cache(maxsize=512)
    def triangle(index):
        if read_faces is not None:
            vertices = read_faces(part["part_id"], [index])[0]
            return tuple(frame.point(vertex) for vertex in vertices)
        mesh = load_mesh()
        return tuple(frame.point(vertex) for vertex in mesh.vertices[mesh.faces[index]])

    @lru_cache(maxsize=4096)
    def inspect(depth, morton):
        record = read(depth, morton)
        if record is None:
            raise WorldError("surface query encountered a missing indexed child")
        if "child_mask" in record:
            return tuple(node(depth + 1, morton * 8 + i)
                         for i in range(8) if record["child_mask"] & (1 << i)), ()
        return (), record.get("surface_refs", ())

    def node(depth, morton):
        bounds = frame.bounds(*_cell_bounds(tree, depth, morton))
        address = {"entity_id": entity["id"], "part_id": part["part_id"], "depth": depth, "morton": morton}
        return _Region(bounds, address, lambda: inspect(depth, morton), triangle)

    return node(0, 0)


def _group(parts, entity_id):
    if len(parts) == 1:
        return parts[0]
    bounds = tuple(tuple(func(p.bounds[end][axis] for p in parts) for axis in range(3))
                   for end, func in enumerate((min, max)))

    @lru_cache(maxsize=1)
    def children():
        middle = len(parts) // 2
        return (_group(parts[:middle], entity_id), _group(parts[middle:], entity_id)), ()

    return _Region(bounds, {"entity_id": entity_id, "part_id": None}, children)


def source_surface(world, entity, part_id, assets, load_mesh, *, indexed_only=False, prefer_bvh=False):
    """Return a lazy surface-region tree and its count of indexed source faces."""
    ref = entity.get("geometry_ref")
    if not ref:
        if part_id is not None:
            raise WorldError("part_id requires an imported geometry asset")
        return _cube_surface(world, entity), 12
    asset = assets.get(ref)
    if asset is None:
        raise WorldError(f"missing geometry asset: {ref}")
    read_faces = getattr(asset, "read_surface_faces", None) if indexed_only else None
    if indexed_only and read_faces is None:
        raise WorldError("indexed_only requires indexed surface faces for the selected asset")
    if not isinstance(asset, IndexedAsset):
        validate_voxel_asset(asset)
    part_by_name = {part["part_id"]: part for part in asset["parts"]}
    roots = []
    face_count = 0
    for name, tree, read in octree_parts(asset, part_id):
        part = part_by_name[name]
        count = part.get("indexed_surface_face_count") if isinstance(asset, IndexedAsset) else None
        if count is None:
            count = len({face for node in tree["nodes"] for face in node.get("surface_refs", ())})
        if _coverage(part, count) != "conservative_complete":
            return None, 0
        face_count += count
        bvh = asset.read_surface_bvh(name) if prefer_bvh and indexed_only and isinstance(asset, IndexedAsset) else None
        if bvh is None:
            roots.append(_part_root(entity, part, tree, read, lambda name=name: load_mesh(ref, name), read_faces))
        else:
            roots.append(bvh.root(entity, name, read_faces))
    if not roots:
        raise WorldError(f"unknown geometry part_id: {part_id}")
    return _group(roots, entity["id"]), face_count
