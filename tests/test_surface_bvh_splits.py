"""Split policy and source coverage invariants for the part-local face index."""

import numpy as np
import pytest

from angrid.geometry.assets.surface_bvh import SurfaceBVH


def verify_layout(tree, triangles):
    """All leaves partition source IDs, and every bound equals its subtree extrema."""
    boxes = np.asarray(tree._bounds).reshape(-1, 2, 3)
    links = np.asarray(tree._links).reshape(-1, 2)
    faces = np.asarray(tree._faces)
    np.testing.assert_array_equal(np.sort(faces), np.arange(len(triangles)))
    pending = [0]
    visited = set()
    slots = []
    while pending:
        i = pending.pop()
        assert i not in visited
        visited.add(i)
        a, b = links[i]
        if a < 0:
            assert 1 <= b <= 4
            positions = range(~a, ~a + b)
            slots.extend(positions)
            group = triangles[faces[positions]]
            lo, hi = group.min(axis=(0, 1)), group.max(axis=(0, 1))
        else:
            assert i < a < len(links) and i < b < len(links)
            pending.extend([a, b])
            lo, hi = np.minimum(boxes[a, 0], boxes[b, 0]), np.maximum(boxes[a, 1], boxes[b, 1])
        np.testing.assert_array_equal(boxes[i], [lo, hi])
    assert len(visited) == len(links)
    assert sorted(slots) == list(range(len(triangles)))


@pytest.mark.parametrize(("count", "strategy"), [(256, "sah"), (257, "median")])
def test_automatic_strategy_is_selected_once_per_part(count, strategy):
    triangles = np.random.default_rng(74).normal(size=(count, 3, 3))
    automatic = SurfaceBVH(triangles)
    forced = SurfaceBVH(triangles, split_strategy=strategy)
    assert automatic.split_strategy == strategy
    assert automatic._links == forced._links
    assert automatic._faces == forced._faces
    verify_layout(automatic, triangles)


def test_sah_can_isolate_a_small_spatial_cluster():
    triangles = np.tile([[[-.2, 0, 0], [.2, 0, 0], [0, .1, 0]]], (12, 1, 1))
    triangles[-1] += [100, 0, 0]
    tree = SurfaceBVH(triangles)
    children = np.asarray(tree._links).reshape(-1, 2)[:1].ravel()
    child_bounds = np.asarray(tree._bounds).reshape(-1, 2, 3)[children]
    assert child_bounds[:, 1, 0].min() < child_bounds[:, 0, 0].max()
    verify_layout(tree, triangles)


@pytest.mark.parametrize("case", ["identical", "extreme", "line", "skewed"])
def test_degenerate_geometry_and_large_exponents_preserve_every_face(case):
    triangles = np.zeros((160, 3, 3))
    if case == "extreme":
        extent = np.finfo(np.float64).max
        triangles[::2, :, 0] = -extent
        triangles[1::2, :, 0] = extent
        triangles[:, 1, 1] = extent
        triangles[:, 2, 2] = -extent
    elif case == "line":
        triangles[:, :, 0] = np.arange(len(triangles))[:, None]
    elif case == "skewed":
        triangles[:, :, 0] = np.ldexp(1., np.arange(-480, 480, 6))[:, None]
        triangles[:, 1, 1] = 1.
    with np.errstate(over="raise", invalid="raise", divide="raise"):
        tree = SurfaceBVH(triangles, split_strategy="sah")
    verify_layout(tree, triangles)
