"""Isolate domain extent at fixed populated geometry; no dense global allocation."""

from contextlib import closing
import json
from pathlib import Path
import random
import sqlite3
from threading import RLock
from time import perf_counter_ns

from bench import HERE, ROOT, LABELS, bounds_leaves, make_dense, make_vdb, vdb


def main():
    from angrid.persistence.store import BranchStore
    path = ROOT / "result/task07/project.angrid"
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro&immutable=1", uri=True)) as src, closing(BranchStore()) as store:
        src.backup(store.db)
        ref, header = store.db.execute(
            "select asset_ref,tree from octree_parts where part_id='A001'").fetchone()
        tree = json.loads(header)
        n = 1 << tree["max_depth"]
        asset = store.indexed_asset(ref, RLock(), part_ids=["A001"], include_surface=False)
        leaves = list(bounds_leaves(lambda d,m: asset.read_node("A001",d,m), tree["max_depth"]))
        cube = make_dense(leaves, LABELS.index("empty"), n)

    rows = []
    for domain in [64,128,256,512,1024]:
        offsets = [(x,y,z) for x in (0,domain-n) for y in (0,domain-n) for z in (0,domain-n)]
        def placed_leaves():
            for dx,dy,dz in offsets:
                for (x,y,z), width, value in leaves:
                    yield (x+dx,y+dy,z+dz), width, value
        start = perf_counter_ns()
        # VDB is unbounded. Keep original voxel pitch/physical transform while indices spread.
        grid = make_vdb(placed_leaves(), 0, tree)
        elapsed = (perf_counter_ns()-start)/1e6
        cells_on = 8*sum(v != 0 for v in cube)
        assert grid.activeVoxelCount() == cells_on
        rng = random.Random(289)
        coords = [tuple(rng.randrange(domain) for _ in range(3)) for _ in range(10000)]
        for dx,dy,dz in offsets:
            coords.extend((rng.randrange(n)+dx, rng.randrange(n)+dy, rng.randrange(n)+dz)
                          for _ in range(1000))
        access = grid.getConstAccessor()
        for x,y,z in coords:
            expected = 0
            for dx,dy,dz in offsets:
                i,j,k = x-dx,y-dy,z-dz
                if 0<=i<n and 0<=j<n and 0<=k<n:
                    expected = cube[(i*n+j)*n+k]
                    break
            assert access.getValue((x,y,z)) == expected
        rows.append(dict(domain_side=domain, active_cells=cells_on, active_fraction=cells_on/domain**3,
                         vdb_bytes=grid.memUsage(), dense_1byte_required=domain**3,
                         dense_2bit_required=domain**3//4, probes=len(coords), build_once_ms=elapsed))
    result = dict(source_asset=ref, copies=8, grid_spacing_m=tree["root_size_m"]/n,
                  dense_bytes_are_formula_not_allocated=True, parts=rows)
    print(json.dumps(rows, indent=2))
    (HERE/"sparse_results.json").write_text(json.dumps(result,indent=2)+"\n",encoding="utf8")


if __name__ == "__main__":
    main()
