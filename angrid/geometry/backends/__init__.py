"""Read-only spatial queries over one immutable AnGrid part in asset-local metres."""

from functools import cached_property

from ..assets.boundary_blocks import expand_boundary_blocks
from ..assets.planar_blocks import expand_tree
from ..queries.cell_selection import walk_selection


class PartQueries:
    """Reuse derived representations across a batch of queries on the same part."""

    def __init__(self, part, read_triangles):
        self.part = part
        self._read_triangles = read_triangles
        self._field = None
        self._bricks = {}

    @classmethod
    def from_store(cls, store, asset_ref, part_id):
        """Bind logical cells and pending surface reads to the same content-addressed asset."""
        from ...core.errors import SurfaceIndexUnavailable, WorldError

        manifest = store.get_asset(asset_ref)
        part = next((p for p in manifest["parts"] if p["part_id"] == part_id), None)
        if part is None:
            raise WorldError(f"unknown geometry part_id: {part_id}")

        def read_triangles():
            try:
                return store.indexed_surface_faces(asset_ref, part_id)
            except SurfaceIndexUnavailable:
                return store.indexed_surface_faces(asset_ref, part_id, rebuild=True)

        return cls(part, read_triangles)

    @cached_property
    def tree(self):
        return expand_tree(expand_boundary_blocks(self.part["octree"]))

    @cached_property
    def triangles(self):
        return self._read_triangles()

    @cached_property
    def dag(self):
        from .topology import VoxelDAG

        return VoxelDAG(self.tree)

    def run(self, request):
        if not isinstance(request, dict) or not isinstance(request.get("op"), str):
            raise ValueError("each query requires an operation name")
        args = dict(request)
        op = args.pop("op")
        if op == "dag-stats" and not args:
            return self.dag.stats()
        if op == "select-dag":
            return walk_selection(self.tree, self.dag.read, **args)
        if op == "select-brick":
            from .brick import BrickTree

            size = args.pop("brick_size", 4)
            if type(size) is not int or size not in (0, 4, 8):
                raise ValueError("brick_size must be 0 (packed tree), 4 or 8")
            if size not in self._bricks:
                self._bricks[size] = BrickTree(self.tree, brick_bits={0: 0, 4: 2, 8: 3}[size])
            return walk_selection(self.tree, self._bricks[size].read, **args)
        if op == "trace-segment":
            from .topology import trace_segment

            return trace_segment(self.dag, **args)
        if op == "material-vdb":
            from .native_vdb import query_material

            return query_material(self.tree, **args)
        if op in ("signed-distance", "dual-contour", "rank-points"):
            from .surface import build_distance_field

            resolution = args.pop("resolution", 6)
            if type(resolution) is not int or not 3 <= resolution <= 32:
                raise ValueError("field resolution must be an integer between 3 and 32")
            if self._field is None or self._field.resolution != resolution:
                self._field = build_distance_field(self.triangles, resolution=resolution)
            if op == "signed-distance":
                return self._field.query(**args)
            if op == "rank-points":
                from .learned import rank_points

                return rank_points(self._field, **args)
            return self._field.dual_contour(**args)
        raise ValueError(f"unknown operation or unsupported arguments: {op}")
