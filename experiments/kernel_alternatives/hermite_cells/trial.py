"""Uniform-grid dual contouring with witnessed Hermite samples on closed box fixtures."""

from collections import defaultdict
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
import sys
from time import perf_counter

import numpy as np
import skimage
from skimage.measure import marching_cubes
import trimesh

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "field"))
from cases import CUBE, exact, source_box


def hermite(start, end, boxes, rotation):
    """All sign-changing edges point from the outside endpoint into material."""
    start, end = start @ rotation, end @ rotation
    direction = end - start
    hits = np.full(len(start), np.inf)
    normals = np.zeros_like(start)
    for low, high in boxes:
        for axis, side in product(range(3), (0, 1)):
            if not np.any(direction[:, axis]):
                continue
            face = (low, high)[side][axis]
            times = np.divide(face - start[:, axis], direction[:, axis],
                              out=np.full(len(start), 2.), where=direction[:, axis] != 0)
            points = start + times[:, None] * direction
            mask = ((times >= 0) & (times <= 1) & (times < hits)
                    & np.all(points >= low - 1e-12, axis=1) & np.all(points <= high + 1e-12, axis=1))
            hits[mask] = times[mask]
            normals[mask] = 0
            normals[mask, axis] = 2 * side - 1
    assert np.isfinite(hits).all()
    points = start + hits[:, None] * direction
    assert np.max(np.abs(exact(points, boxes))) < 1e-10
    return points @ rotation.T, normals @ rotation.T


def dual(field, origin, h, boxes, rotation):
    cells = defaultdict(list)
    points, normals, rings = [], [], []
    for axis in range(3):
        low, high = [slice(None)] * 3, [slice(None)] * 3
        low[axis], high[axis] = slice(None, -1), slice(1, None)
        inside = field[tuple(low)] < 0
        keys = np.argwhere(inside != (field[tuple(high)] < 0))
        p = origin + keys * h
        q = p + np.eye(3)[axis] * h
        flip = inside[tuple(keys.T)]
        crosses, ns = hermite(np.where(flip[:, None], q, p), np.where(flip[:, None], p, q), boxes, rotation)
        u, v = (axis + 1) % 3, (axis + 2) % 3
        for key, point, normal, forward in zip(keys, crosses, ns, flip):
            ring = []
            for du, dv in ((-1, -1), (0, -1), (0, 0), (-1, 0)):
                index = key.copy()
                index[u] += du
                index[v] += dv
                assert np.all(index >= 0) and np.all(index < np.array(field.shape) - 1)
                cell = tuple(index)
                cells[cell].append(len(points))
                ring.append(cell)
            rings.append(ring if forward else ring[::-1])
            points.append(point)
            normals.append(normal)
    points, normals = np.array(points), np.array(normals)
    index = {cell: k for k, cell in enumerate(cells)}
    faces = []
    for ring in rings:
        a, b, c, d = (index[cell] for cell in ring)
        faces.extend(((a, b, c), (a, c, d)))
    centers, qef, bounded = [], [], []
    fallbacks = 0
    for key, ids in cells.items():
        pts, ns = points[ids], normals[ids]
        center = np.mean(pts, axis=0)
        # Solve relative to the mass point to anchor rank-deficient planar and edge cells.
        offset = np.linalg.lstsq(ns, np.sum(ns * (pts - center), axis=1), rcond=1e-10)[0]
        minimizer = center + offset
        qef.append(minimizer)
        lower = origin + np.array(key) * h
        if np.any(minimizer < lower - 1e-12) or np.any(minimizer > lower + h + 1e-12):
            minimizer = center
            fallbacks += 1
        centers.append(center)
        bounded.append(minimizer)
    meshes = {key: trimesh.Trimesh(vertices, faces, process=False)
              for key, vertices in (("edge_hit_mean", centers), ("hermite_qef", qef), ("bounded_qef", bounded))}
    return meshes, {"sign_changing_edges": len(points), "out_of_cell_fallbacks": fallbacks}


def measure(mesh, boxes, rotation):
    corners = np.vstack([np.array(list(product(*zip(lo, hi)))) for lo, hi in boxes]) @ rotation.T
    distance = trimesh.proximity.closest_point(mesh, corners)[1]
    samples = np.vstack([mesh.vertices, mesh.triangles_center]) @ rotation
    return {"vertices": len(mesh.vertices), "triangles": len(mesh.faces),
            "closed": bool(mesh.is_watertight), "components": len(mesh.split(only_watertight=False)),
            "area_below_1e_minus_14_m2": int((mesh.area_faces < 1e-14).sum()),
            "consistent_winding": bool(mesh.is_winding_consistent),
            "max_source_corner_to_mesh_m": float(distance.max()),
            "max_sampled_mesh_to_source_m": float(np.abs(exact(samples, boxes)).max())}


def trial(name, boxes, origin, h, n, rotation):
    xyz = origin + np.moveaxis(np.indices((n + 1,) * 3), 0, -1) * h
    field = exact(xyz @ rotation, boxes)
    assert min(np.abs(field).ravel()) > 1e-10
    start = perf_counter()
    verts, faces, _, _ = marching_cubes(field.astype(np.float32), 0., spacing=(h,) * 3)
    mc = trimesh.Trimesh(verts + origin, faces, process=False)
    mc_ms = (perf_counter() - start) * 1000
    start = perf_counter()
    meshes, info = dual(field, origin, h, boxes, rotation)
    return {"case": name, "pitch_m": h, "cells_per_axis": n, "source_components": len(boxes), **info,
            "mc_ms": mc_ms, "all_dual_arms_and_hermite_ms": (perf_counter() - start) * 1000,
            "outputs": {key: measure(mesh, boxes, rotation) for key, mesh in
                        {"marching_cubes": mc, **meshes}.items()}}


def run():
    box = source_box()
    angle = np.deg2rad(23)
    rotate = np.array([[np.cos(angle), -np.sin(angle), 0], [np.sin(angle), np.cos(angle), 0], [0, 0, 1]])
    cube = trial("rotated_task07", box[None], np.array([-2.103, -2.111, -2.107]), .175, 24, rotate)
    assert cube["outputs"]["hermite_qef"]["max_source_corner_to_mesh_m"] < 1e-9
    # A two-piece 8 mm slot placed between the coarse grid's x=0 and x=0.0125 planes.
    coupon = np.array([[[-.103, -.084, -.060], [.00225, .085, .061]],
                       [[.01025, -.084, -.060], [.104, .085, .061]]])
    slot_cases = [trial("synthetic_slot", coupon, np.full(3, -.15), .30 / n, n, np.eye(3)) for n in (24, 48)]
    shifted = trial("synthetic_slot_rephased", coupon, np.array([-.14375, -.15, -.15]), .30 / 24, 24, np.eye(3))
    assert all(row["closed"] and row["components"] == 1 for row in cube["outputs"].values())
    for case, expected in zip([*slot_cases, shifted], [1, 2, 2]):
        assert all(row["closed"] and row["components"] == expected for row in case["outputs"].values())
    return {"source_sha256": sha256(CUBE.read_bytes()).hexdigest(), "numpy": np.__version__,
            "skimage": skimage.__version__, "trimesh": trimesh.__version__, "cases": [cube, *slot_cases, shifted]}


if __name__ == "__main__":
    (HERE / "results.json").write_text(json.dumps(run(), indent=2, allow_nan=False) + "\n", encoding="utf8")
