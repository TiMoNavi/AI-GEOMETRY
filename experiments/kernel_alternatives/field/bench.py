"""Dense sampled SDF: interpolated queries, Lipschitz filtering, exact fallback."""
import argparse
from hashlib import sha256
import json
from math import ceil
import os
from pathlib import Path
from platform import platform, python_version
from time import perf_counter_ns

import numpy as np
import trimesh
from threadpoolctl import threadpool_limits

from cases import CUBE, DOMAIN, HERE, boxes_for, exact, probes


CORNERS = np.array([[i, j, k] for i in (0, 1) for j in (0, 1) for k in (0, 1)])
THRESHOLD = .001
NUMERIC_MARGIN = 2e-6


class Field:
    def __init__(self, boxes, cells, sample=exact):
        self.cells = cells
        self.spacing = 2 * DOMAIN / cells
        self.values = np.empty((cells + 1,) * 3, dtype=np.float32)
        axis = np.linspace(-DOMAIN, DOMAIN, cells + 1)
        yz = np.array(np.meshgrid(axis, axis, indexing="ij")).reshape(2, -1).T
        points = np.empty((len(yz), 3))
        points[:, 1:] = yz
        for i, x in enumerate(axis):
            points[:, 0] = x
            self.values[i] = sample(points, boxes).reshape(cells + 1, cells + 1)

    def cell(self, points):
        q = (points + DOMAIN) / self.spacing
        if np.any(q < 0) or np.any(q > self.cells):
            raise ValueError("point outside sampled domain")
        lower = np.minimum(q.astype(np.intp), self.cells - 1)
        frac = q - lower
        addresses = lower[:, None, :] + CORNERS
        vals = self.values[addresses[:, :, 0], addresses[:, :, 1], addresses[:, :, 2]]
        return frac, vals

    def interpolated(self, points):
        frac, vals = self.cell(points)
        weights = np.prod(np.where(CORNERS, frac[:, None, :], 1-frac[:, None, :]), axis=2)
        return np.sum(weights * vals, axis=1)

    def interval(self, points):
        frac, vals = self.cell(points)
        radii = np.linalg.norm(frac[:, None, :] - CORNERS, axis=2)*self.spacing
        return ((vals-radii).max(axis=1)-NUMERIC_MARGIN,
                (vals+radii).min(axis=1)+NUMERIC_MARGIN)

    def decide(self, points, boxes, sample=exact):
        lo, hi = self.interval(points)
        ret = lo >= THRESHOLD
        undecided = (lo < THRESHOLD) & (hi >= THRESHOLD)
        if np.any(undecided):
            ret[undecided] = sample(points[undecided], boxes) >= THRESHOLD
        return ret


def runtimes(calls, rounds, loops):
    raw = {label: [] for label, _ in calls}
    for _, call in calls:
        call()
    for i in range(rounds):
        order = calls[i % len(calls):] + calls[:i % len(calls)]
        for label, call in order:
            start = perf_counter_ns()
            for _ in range(loops):
                call()
            raw[label].append((perf_counter_ns()-start)/1e6/loops)
    return {k: {"p50_ms": float(np.median(v)), "p95_ms": sorted(v)[ceil(.95*rounds)-1], "ms": v}
            for k, v in raw.items()}


def validate_mesh(name, boxes, holdouts):
    # Unsigned distances from all triangles independently check the box formula.
    if name == "cube":
        mesh = trimesh.load_scene(CUBE, process=False).to_mesh()
        from cases import Z_UP
        mesh.apply_transform(Z_UP)
        mesh.apply_translation(-mesh.bounds.mean(axis=0))
    else:
        meshes = []
        for lo, hi in boxes:
            mesh = trimesh.creation.box(extents=hi-lo)
            mesh.apply_translation((lo+hi)/2)
            meshes.append(mesh)
        mesh = trimesh.util.concatenate(meshes)
    points = np.concatenate([p[::4] for p in holdouts.values()])
    nearest = trimesh.proximity.closest_point_naive(mesh, points)[1]
    err = float(np.max(np.abs(nearest - np.abs(exact(points, boxes)))))
    assert err < 1e-11
    return {"unsigned_check_count":len(points), "max_error_m":err}


def run(args):
    report = dict(python=python_version(), platform=platform(), numpy=np.__version__, trimesh=trimesh.__version__,
                  pid=os.getpid(), mesh_sha256=sha256(CUBE.read_bytes()).hexdigest(), seed=20261203,
                  threshold_m=THRESHOLD, storage_numeric_margin_m=NUMERIC_MARGIN, batch=args.batch,
                  query_rounds=args.rounds, inner_iterations=args.loops, fixtures={})
    for name in ("cube", "slot"):
        boxes = boxes_for(name)
        holdouts = probes(name, batch=args.batch)
        fixtures = {"integrity":validate_mesh(name, boxes, holdouts), "by_cell_size":{}}
        report["fixtures"][name] = fixtures
        for cells in (32, 64, 128):
            start = perf_counter_ns()
            field = Field(boxes, cells)
            build_ms = (perf_counter_ns()-start)/1e6
            row = dict(pitch_m=field.spacing, dimensions=list(field.values.shape),
                       bytes=field.values.nbytes, build_ms=build_ms, probes={})
            fixtures["by_cell_size"][str(cells)] = row
            for group, pts in holdouts.items():
                ground = exact(pts, boxes)
                y = ground >= THRESHOLD
                interp = field.interpolated(pts)
                lo, hi = field.interval(pts)
                low = hi < THRESHOLD
                high = lo >= THRESHOLD
                unresolved = np.count_nonzero(~(low | high))
                assert (lo <= ground).all() and (hi >= ground).all()
                assert not np.any(high & ~y) and not np.any(low & y)
                assert np.array_equal(field.decide(pts, boxes), y)
                times = runtimes([("exact", lambda: exact(pts, boxes) >= THRESHOLD),
                                  ("interp", lambda: field.interpolated(pts) >= THRESHOLD),
                                  ("safe_then_exact", lambda: field.decide(pts, boxes))], args.rounds,args.loops)
                saving = times["exact"]["p50_ms"] - times["safe_then_exact"]["p50_ms"]
                row["probes"][group] = dict(truth_positive=int(y.sum()), n=len(pts),
                    interp_error_p95_m=float(np.quantile(abs(interp-ground), .95)),
                    interp_error_max_m=float(abs(interp-ground).max()),
                    interp_false_pass=int(np.sum((interp >= THRESHOLD) & ~y)),
                    interp_false_fail=int(np.sum((interp < THRESHOLD) & y)),
                    fallback_count=int(unresolved), certified_wrong=0, times=times,
                    break_even_safe_batches=ceil(build_ms/saving) if saving > 0 else None)
            if name == "slot":
                point = np.array([[.0125, .1, .1]])
                lo, hi = field.interval(point)
                row["gap_midpoint_m"] = dict(exact=float(exact(point, boxes)[0]),
                    interpolated=float(field.interpolated(point)[0]), lower=float(lo[0]), upper=float(hi[0]))
    args.output.write_text(json.dumps(report, indent=2, allow_nan=False)+"\n", encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--rounds", type=int, default=21)
    parser.add_argument("--loops", type=int, default=3)
    parser.add_argument("--batch", type=int, default=512)
    parser.add_argument("--output", type=Path, default=HERE/"results.json")
    with threadpool_limits(limits=1):
        run(parser.parse_args())
