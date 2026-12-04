"""Closed disjoint boxes and reproducible holdouts for signed-distance experiments."""
from functools import lru_cache
from pathlib import Path
import numpy as np
import trimesh


HERE = Path(__file__).resolve().parent
CUBE = HERE.parents[2] / "result/task07/模型/A-cube.glb"
DOMAIN = 1.6
SLOT = .0125
HALF_GAP = .004
Z_UP = np.array([[1, 0, 0, 0], [0, 0, -1, 0], [0, 1, 0, 0], [0, 0, 0, 1]])


@lru_cache(maxsize=1)
def source_box():
    mesh = trimesh.load_scene(CUBE, process=False).to_mesh()
    mesh.apply_transform(Z_UP)
    assert np.allclose(mesh.extents, 2.5) and len(mesh.faces) == 12
    mesh.merge_vertices()
    assert mesh.is_watertight and mesh.is_winding_consistent and len(mesh.vertices) == 8
    assert np.isclose(mesh.volume, np.prod(mesh.extents))
    for tri in mesh.triangles:
        assert any(np.all(tri[:, axis] == side[axis]) for axis in range(3) for side in mesh.bounds)
    return mesh.bounds - mesh.bounds.mean(axis=0)


def boxes_for(name):
    bounds = source_box()
    if name == "cube":
        return bounds[None].copy()
    if name != "slot":
        raise ValueError(name)
    boxes = np.stack([bounds, bounds])
    boxes[0, 1, 0] = SLOT - HALF_GAP
    boxes[1, 0, 0] = SLOT + HALF_GAP
    return boxes


def exact(points, boxes):
    """Euclidean distance to material boundary, positive outside, negative inside."""
    points = np.asarray(points)
    result = np.full(points.shape[:-1], np.inf)
    for lo, hi in boxes:
        q = np.maximum(lo - points, points - hi)
        unsigned = np.linalg.norm(q.clip(min=0), axis=-1)
        result = np.minimum(result, unsigned + np.minimum(q.max(axis=-1), 0))
    return result


def probes(name, seed=20261203, batch=512):
    rng = np.random.default_rng(seed)
    out = {"uniform": rng.uniform(-DOMAIN, DOMAIN, size=(batch, 3))}
    faces = rng.uniform(-1.1, 1.1, (batch, 3))
    axes = np.arange(batch) % 3
    faces[np.arange(batch), axes] = rng.choice([-1, 1], batch) * (1.25 + rng.uniform(-.002, .004, batch))
    out["face_1mm"] = faces
    edge = rng.uniform(-1.2, 1.2, (batch, 3))
    for i, axis in enumerate(axes):
        dims = [axis, (axis + 1) % 3] if i % 2 == 0 else [0, 1, 2]
        edge[i, dims] = rng.choice([-1, 1], len(dims)) * (1.25 + rng.uniform(-.006, .006, len(dims)))
    out["edge_corner"] = edge
    if name == "slot":
        narrow = rng.uniform(-1.15, 1.15, (batch, 3))
        narrow[:, 0] = SLOT + rng.uniform(-.007, .007, batch)
        out["slot_1mm"] = narrow
    return out
