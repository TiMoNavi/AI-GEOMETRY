"""Cross-check compact box covers against individual cell interiors."""

from fractions import Fraction
from itertools import combinations, product
from math import inf, nextafter
from random import Random

import pytest

from angrid.core.errors import WorldError
from angrid.geometry.assets.voxel_assets import _morton_path
from angrid.geometry.queries.cell_selection import normalize_regions, regions_covering_local_box


def dense_cover(tree, box, depth):
    """Select cell intervals by strict positive overlap on all three axes."""
    pitch = Fraction(tree["root_size_m"]) / (1 << depth)
    axes = []
    for lo, hi, origin in zip(*box, tree["origin_m"]):
        start = Fraction(origin)
        axes.append([i for i in range(1 << depth)
                     if start + (i + 1) * pitch > lo and start + i * pitch < hi])
    return [{"depth": depth, "morton": _morton_path(coords, depth)} for coords in product(*axes)]


def verify_box(tree, box, depth):
    expected = dense_cover(tree, box, depth)
    canonical = regions_covering_local_box(tree, box, depth, canonical=True)
    assert canonical == normalize_regions(expected, tree["max_depth"])
    assert regions_covering_local_box(tree, box, depth) == expected


def test_all_aligned_boxes_in_four_by_four_by_four_grid():
    tree = {"origin_m": [0, 0, 0], "root_size_m": 4, "max_depth": 5}
    intervals = list(combinations(range(5), 2))
    for spans in product(intervals, repeat=3):
        verify_box(tree, list(zip(*spans)), 2)


def test_fractional_clipped_and_translated_boxes():
    rng = Random(4101)
    tree = {"origin_m": [-3.125, 8.75, -0.5], "root_size_m": 2.375, "max_depth": 4}
    for _ in range(96):
        depth = rng.randrange(5)
        quarter_cells = 4 << depth
        intervals = []
        for origin in tree["origin_m"]:
            endpoints = sorted(rng.sample(range(-4, quarter_cells + 5), 2))
            intervals.append([origin + tree["root_size_m"] * i / quarter_cells for i in endpoints])
        verify_box(tree, list(zip(*intervals)), depth)


def test_one_ulp_on_either_side_of_large_coordinate_cell_face():
    origin = float(2**40)
    tree = {"origin_m": [origin, -origin, 0], "root_size_m": 8, "max_depth": 4}
    face = origin + 3
    for start, end in ((nextafter(face, -inf), face), (face, nextafter(face, inf)),
                       (nextafter(face, -inf), nextafter(face, inf))):
        verify_box(tree, [[start, -origin, 0], [end, 10 - origin, 8]], 4)


def test_large_cover_keeps_original_cell_count_limit_and_empty_behavior():
    tree = {"origin_m": [0, 0, 0], "root_size_m": 128, "max_depth": 17}
    box = [[0, 0, 0], [32, 32, 32]]
    assert regions_covering_local_box(tree, box, 7, max_regions=32768, canonical=True) == [
        {"depth": 2, "morton": 0}
    ]
    for canonical in (False, True):
        with pytest.raises(WorldError, match="32768 cells at depth 7"):
            regions_covering_local_box(tree, box, 7, max_regions=32767, canonical=canonical)
        assert regions_covering_local_box(tree, [[128, 0, 0], [129, 1, 1]], 17,
                                          max_regions=0, canonical=canonical) == []
