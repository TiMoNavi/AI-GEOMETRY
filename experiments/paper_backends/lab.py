"""Run optional spatial backends on a read-only AnGrid archive snapshot."""

import argparse
from functools import cached_property
import json
from pathlib import Path
import sqlite3
import sys

from angrid.geometry.assets.boundary_blocks import expand_boundary_blocks
from angrid.geometry.assets.planar_blocks import expand_tree
from angrid.geometry.queries.cell_selection import walk_selection
from angrid.persistence.surface_faces import read_faces


class ArchivePart:
    """Bind logical voxels and indexed source triangles to one stored part."""

    def __init__(self, project, part_id, asset_ref=None):
        self.part_id = part_id
        uri = Path(project).resolve().as_uri() + "?mode=ro"
        self.db = sqlite3.connect(uri, uri=True)
        try:
            self.db.execute("BEGIN")
            sql = "SELECT id,asset_ref FROM octree_parts WHERE part_id=?"
            args = [part_id]
            if asset_ref is not None:
                sql += " AND asset_ref=?"
                args.append(asset_ref)
            matches = self.db.execute(sql, args).fetchmany(2)
            if not matches:
                raise ValueError("part has no matching archived octree index")
            if len(matches) > 1:
                raise ValueError("part ID is ambiguous; specify --asset-ref")
            self.part_key, self.asset_ref = matches[0]
            row = self.db.execute("SELECT manifest FROM assets WHERE id=?", (self.asset_ref,)).fetchone()
            if row is None:
                raise ValueError("indexed part has no matching asset manifest")
            asset = json.loads(row[0])
            if asset["asset_ref"] != self.asset_ref:
                raise ValueError("manifest and index asset references differ")
            self.part = next(p for p in asset["parts"] if p["part_id"] == part_id)
        except BaseException:
            self.db.close()
            raise
        self._field = None
        self._resolution = None
        self._bricks = {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.db.close()

    @cached_property
    def tree(self):
        return expand_tree(expand_boundary_blocks(self.part["octree"]))

    @cached_property
    def triangles(self):
        return read_faces(self.db, self.part_key, self.part["triangle_count"], None)

    @cached_property
    def dag(self):
        from .topology import VoxelDAG

        return VoxelDAG(self.tree)

    def run(self, request):
        """Run one JSON operation. Spatial coordinates are asset-local."""
        if not isinstance(request, dict) or "op" not in request:
            raise ValueError("each request must be an object with an op")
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
            if type(resolution) is not int:
                raise ValueError("resolution must be an integer")
            if self._field is None or self._resolution != resolution:
                self._field = build_distance_field(self.triangles, resolution=resolution)
                self._resolution = resolution
            if op == "signed-distance":
                return self._field.query(**args)
            if op == "rank-points":
                from .learned import rank_points

                return rank_points(self._field, **args)
            return self._field.dual_contour(**args)
        raise ValueError(f"unknown operation or unsupported arguments: {op}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("--part", required=True)
    parser.add_argument("--asset-ref")
    opts = parser.parse_args()
    requests = json.load(sys.stdin)
    if not isinstance(requests, list):
        requests = [requests]
    with ArchivePart(opts.project, opts.part, opts.asset_ref) as part:
        results = [{"op": r["op"], "result": part.run(r)} for r in requests]
        receipt = {"asset_ref": part.asset_ref, "part_id": part.part_id,
                   "coordinate_space": "asset_local", "operations": results}
    print(json.dumps(receipt, allow_nan=False, separators=(",", ":")))


if __name__ == "__main__":
    main()
