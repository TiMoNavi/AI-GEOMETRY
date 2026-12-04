"""Evaluate surface extents on deterministic boundary samples of the archived task 07."""

from contextlib import closing
from fractions import Fraction
from pathlib import Path
from threading import RLock
import json
import random
import sqlite3
import sys

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
from angrid.persistence.store import BranchStore
from angrid.geometry.assets.voxel_assets import _decode_morton
from surface_extent import build_extent


def exact_intersects(triangle, lo, hi, axis, plane):
    # Independent axis-plane/triangle intersection, then segment-vs-box clipping.
    vertices = [tuple(map(Fraction, v)) for v in triangle]
    points = []
    for a, b in zip(vertices, vertices[1:] + vertices[:1]):
        da, db = a[axis] - plane, b[axis] - plane
        if da == 0:
            points.append(a)
        if da * db < 0:
            t = da / (da - db)
            points.append(tuple(x + t * (y - x) for x, y in zip(a, b)))
    points = list(dict.fromkeys(points))
    if len(points) > 2:  # Coplanar triangle vs rectangle, using separating axes.
        i, j = [k for k in range(3) if k != axis]
        edges = zip(points, points[1:] + points[:1])
        normals = [(1, 0), (0, 1)] + [(a[j]-b[j], b[i]-a[i]) for a,b in edges]
        rectangle = [(x, y) for x in (lo[i], hi[i]) for y in (lo[j], hi[j])]
        for x,y in normals:
            a_proj = [x*v[i]+y*v[j] for v in points]
            b_proj = [x*u+y*v for u,v in rectangle]
            if max(a_proj) < min(b_proj) or max(b_proj) < min(a_proj):
                return False
        return True
    if not points:
        return False
    start, end = points[0], points[-1]
    t0, t1 = Fraction(0), Fraction(1)
    for k in range(3):
        delta = end[k] - start[k]
        if delta:
            a, b = sorted(((lo[k] - start[k])/delta, (hi[k] - start[k])/delta))
            t0, t1 = max(t0, a), min(t1, b)
        elif not lo[k] <= start[k] <= hi[k]:
            return False
    return t0 <= t1


def trial(source, out):
    with closing(BranchStore()) as store:
        source.backup(store.db)
        for ref, part, header in source.execute("select asset_ref,part_id,tree from octree_parts order by part_id"):
            tree = json.loads(header)
            asset = store.indexed_asset(ref, RLock(), part_ids=[part], include_surface=True)
            pending, boundary = [(0, 0)], []
            while pending:
                d, m = pending.pop()
                node = asset.read_node(part, d, m)
                if node.get("state") == "boundary":
                    boundary.append((d, m))
                mask = node.get("child_mask", 0)
                pending.extend((d+1, m*8+j) for j in range(8) if mask & (1<<j))
            mesh = asset.read_surface_faces(part)
            tri_min, tri_max = mesh.min(axis=1), mesh.max(axis=1)
            stats = dict(sample_cells=0, planes=0, excluded=0, truly_disjoint=0, false_exclusions=0,
                         verified_empty_cells=0, extent_value_bytes=0)
            origin = tuple(map(Fraction, tree["origin_m"]))
            for d, m in random.Random(20261203).sample(sorted(boundary), min(50, len(boundary))):
                width = Fraction(tree["root_size_m"]) / (1<<d)
                lo = tuple(a + b * width for a,b in zip(origin, _decode_morton(m,d)))
                hi = tuple(a + width for a in lo)
                # Outward-rounded AABB broad phase over ALL source faces, independent of stored face lists.
                low = np.nextafter(np.asarray(lo, dtype=float), -np.inf)
                high = np.nextafter(np.asarray(hi, dtype=float), np.inf)
                tris = mesh[((tri_min <= high) & (tri_max >= low)).all(axis=1)]
                extent = build_extent((lo, hi), tris, complete=True)
                stats["sample_cells"] += 1
                stats["extent_value_bytes"] += len(extent.codes)
                stats["verified_empty_cells"] += not extent.codes
                for axis in range(3):
                    for fraction in (Fraction(1,4), Fraction(1,2), Fraction(3,4)):
                        plane = lo[axis] + fraction * width
                        miss = extent.excludes_axis_plane((lo,hi), axis, plane)
                        hit = any(exact_intersects(t,lo,hi,axis,plane) for t in tris)
                        stats["planes"] += 1
                        stats["excluded"] += miss
                        stats["truly_disjoint"] += not hit
                        stats["false_exclusions"] += miss and hit
            assert stats["false_exclusions"] == 0
            out[part] = stats


if __name__ == "__main__":
    part_results = {}
    archive = ROOT / "result/task07/project.angrid"
    with closing(sqlite3.connect(archive.as_uri()+"?mode=ro&immutable=1",uri=True)) as src:
        trial(src, part_results)
    print(json.dumps(part_results, indent=2))
    (HERE/"surface_results.json").write_text(json.dumps(part_results,indent=2)+"\n",encoding="utf8")
