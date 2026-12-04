"""Compare production indexed surface traversal against a median triangle BVH."""

import argparse
from array import array
from contextlib import closing
from functools import lru_cache
from hashlib import sha256
import json
from math import ceil, sqrt
from pathlib import Path
import platform
import sqlite3
from statistics import median
import sys
from threading import RLock
from time import perf_counter
from unittest.mock import patch

import numpy as np
import trimesh

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))
from angrid.geometry.assets.source_surfaces import _Region
from angrid.geometry.io.glb_voxelization import voxelize_glb
from angrid.geometry.queries import surface_clearance
from angrid.geometry.spatial.oriented_box import BoxFrame
from angrid.persistence.store import BranchStore


class BVH:
    def __init__(self, triangles):
        low = triangles.min(axis=1)
        high = triangles.max(axis=1)
        centers = (low + high) * .5
        self.boxes = array("d")
        self.links = array("i")
        self.face_ids = array("I")

        def build(ids):
            idx = len(self.links) // 2
            self.boxes.extend(low[ids].min(axis=0))
            self.boxes.extend(high[ids].max(axis=0))
            self.links.extend((0, 0))
            if len(ids) <= 4:
                self.links[2*idx] = ~len(self.face_ids)
                self.links[2*idx+1] = len(ids)
                self.face_ids.extend(ids.tolist())
            else:
                axis = np.ptp(centers[ids], axis=0).argmax()
                ordered = ids[np.argsort(centers[ids, axis], kind="stable")]
                middle = len(ordered)//2
                self.links[2*idx] = build(ordered[:middle])
                self.links[2*idx+1] = build(ordered[middle:])
            return idx

        build(np.arange(len(triangles)))

    @property
    def array_bytes(self):
        return sum(a.itemsize*len(a) for a in (self.boxes,self.links,self.face_ids))

    def root(self, entity, part, asset):
        frame = BoxFrame(entity)

        @lru_cache(maxsize=512)
        def triangle(i):
            xyz = asset.read_surface_faces(part, [i])[0]
            return tuple(frame.point(v) for v in xyz)

        @lru_cache(maxsize=4096)
        def node(i):
            lo, hi = self.boxes[6*i:6*i+3], self.boxes[6*i+3:6*i+6]
            def inspect():
                a,b = self.links[2*i:2*i+2]
                if a < 0:
                    return (), self.face_ids[~a:~a+b]
                return (node(a),node(b)), ()
            return _Region(frame.bounds(lo,hi), {"entity_id":entity["id"], "part_id":part, "node":i},
                           inspect, triangle)
        return node(0), len(self.face_ids)


def ms(start):
    return (perf_counter()-start)*1000


def load_assets(store):
    assets = {}
    for ref,part in list(store.db.execute("select asset_ref,part_id from octree_parts")):
        assets[part] = (ref,store.indexed_asset(ref,RLock(),part_ids=[part],include_surface=True))
    extras = {
        "sheet":trimesh.Trimesh(vertices=[[0,0,0],[2,0,0],[2,0,2],[0,0,2]],
                                faces=[[0,1,2],[0,2,3]],process=False),
        "slope":trimesh.Trimesh(vertices=[[0,0,0],[2,2,0],[2,2,2],[0,0,2]],
                                faces=[[0,1,2],[0,2,3]],process=False),
        "inner":trimesh.creation.box(extents=(.5,.5,.5))}
    for part,mesh in extras.items():
        scene=trimesh.Scene()
        scene.add_geometry(mesh,node_name=part)
        faces={}
        manifest=voxelize_glb(scene.export(file_type="glb"),.2,surface_faces=faces)
        ref=manifest["asset_ref"]
        store.put_asset(ref,manifest,surface_faces=faces)
        assets[part]=(ref,store.indexed_asset(ref,RLock(),part_ids=[part],include_surface=True))
    return assets


def run(repeats,controls):
    archive=ROOT/"result/task07/project.angrid"
    with closing(sqlite3.connect(archive.as_uri()+"?mode=ro&immutable=1",uri=True)) as inp, closing(BranchStore()) as store:
        inp.backup(store.db)
        assets=load_assets(store)
        bindings={ref:a for ref,a in assets.values()}
        trees, costs, extents = {}, {}, {}
        for part,(ref,asset) in assets.items():
            start=perf_counter()
            mesh=asset.read_surface_faces(part)
            tree=BVH(mesh)
            elapsed=ms(start)
            trees[part]=tree
            extents[part]=(mesh.min(axis=(0,1)),mesh.max(axis=(0,1)))
            costs[part]=dict(preparation_ms=elapsed,faces=len(mesh),extra_buffer_bytes=tree.array_bytes)
        production = surface_clearance.source_surface
        def octree(world,entity,part,selected,loader,*,indexed_only,prefer_bvh=False):
            return production(world,entity,part,selected,loader,indexed_only=indexed_only,prefer_bvh=False)

        def provider(world,entity,part,selected,loader,*,indexed_only,prefer_bvh=False):
            return trees[part].root(entity,part,selected[entity["geometry_ref"]])

        zero=np.zeros(3)
        cases=[]
        # Closest cube side is an entire plane; a sphere extremal vertex projects inside its footprint.
        def place(a,b,gap):
            alo,ahi=extents[a]
            blo,bhi=extents[b]
            shift=(alo+ahi-blo-bhi)/2
            shift[0]=ahi[0]+gap-blo[0]
            return shift
        scenes=[
            ("parallel-planes","sheet","sheet",[0,0,1/512],1/512,False),
            ("far-planes","sheet","sheet",[0,0,1],1,False),
            ("curved-near-plane","A002","A001",place("A002","A001",1/512),1/512,False),
            ("nested-closed","A002","inner",(sum(extents["A002"])-sum(extents["inner"]))/2,1,True)]
        if controls:
            scenes=[("slope-45","slope","slope",[0,0,1/128],1/(128*sqrt(2)),False),
                    ("far-root","sheet","sheet",[0,0,10],10,False),
                    ("plane-equality","sheet","sheet",[0,0,1/512],1/512,False)]
        for label,a,b,shift,dist,overlap in scenes:
            entities=[dict(id=id_,geometry_version=0,translation_m=list(map(float,delta)),local_cell=[0,0,0],
                           geometry_ref=assets[p][0],local_bounds_m={"min":extents[p][0].tolist(),
                           "max":np.maximum(extents[p][1], extents[p][0]+1e-6).tolist()})
                      for id_,p,delta in (("a",a,zero),("b",b,shift))]
            world=dict(format_version=2,version=2,parent_version=1,unit="m",up_axis="Z",cell_size_m=.1,entities=entities)
            thresholds=[("below",dist+1/1024),("at_least",dist-1/1024)]
            if label=="far-root":
                thresholds=[("root-prune",1)]
            if label=="plane-equality":
                thresholds=[("equality",dist)]
            for decision, threshold in thresholds:
                samples={"octree":[],"bvh":[]}
                profiles={}
                for k in range(repeats+1):
                    for mode in (("octree","bvh") if k%2==0 else ("bvh","octree")):
                        with patch.object(surface_clearance,"source_surface",octree if mode=="octree" else provider):
                            start=perf_counter()
                            search=surface_clearance.prepare_surface_clearance(world,"a","b",part_a_id=a,
                                part_b_id=b,query_options={"threshold_m":threshold},geometry_assets=bindings,indexed_only=True)
                            result=search(1_000_000,1_000_000)
                            elapsed=ms(start)
                        assert result["meets_threshold"] is (dist>=threshold), (label,threshold,mode,result)
                        lo,hi=result["distance_interval_m"]
                        assert lo <= dist+1e-12 and (hi is None or hi>=dist-1e-12), (label,lo,dist,hi)
                        if k:
                            samples[mode].append(elapsed)
                        profiles[mode]={key:result[key] for key in ("stop_reason","visited_pairs","triangle_pairs_tested",
                                                    "candidate_pairs_checked","distance_interval_m","meets_threshold")}
                        profiles[mode]["witness"]=result["evidence"]
                timings={mode:dict(raw_ms=raw,p50_ms=median(raw),p95_ms=sorted(raw)[ceil(.95*len(raw))-1])
                         for mode,raw in samples.items()}
                delta=timings["octree"]["p50_ms"]-timings["bvh"]["p50_ms"]
                setup=sum(costs[p]["preparation_ms"] for p in set((a,b)))
                cases.append(dict(case=label,decision=decision,threshold_m=threshold,known_distance_m=dist,
                                  enclosing_material_overlap=overlap,parts=[a,b],times=timings,profiles=profiles,
                                  marginal_reuse_count=ceil(setup/delta) if delta>0 else None))
                print(label,decision,*(round(timings[m]["p50_ms"],3) for m in ("octree","bvh")),flush=True)
        return dict(python=sys.version,platform=platform.platform(),archive_sha256=sha256(archive.read_bytes()).hexdigest(),
                    repeats=repeats,build=costs,cases=cases)

if __name__=="__main__":
    ap=argparse.ArgumentParser()
    ap.add_argument("--repeats",type=int,default=5)
    ap.add_argument("--controls",action="store_true")
    ap.add_argument("--output",type=Path)
    args=ap.parse_args()
    if args.repeats<1:
        ap.error("at least one timed run required")
    destination=args.output or HERE/("controls.json" if args.controls else "results.json")
    destination.write_text(json.dumps(run(args.repeats,args.controls),indent=2)+"\n",encoding="utf8")
