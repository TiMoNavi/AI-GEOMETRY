import random
import unittest

from angrid.core.errors import WorldError
from angrid.geometry.queries.cell_selection import normalize_regions
from angrid.geometry.queries.cell_sets import combine_regions


def cell(depth, morton):
    return {"depth": depth, "morton": morton}


def rasterize(regions, depth):
    indices = set()
    for region in regions:
        width = 8 ** (depth - region["depth"])
        start = region["morton"] * width
        indices.update(range(start, start + width))
    return indices


class CellSetTests(unittest.TestCase):
    def test_empty_and_root(self):
        self.assertEqual(combine_regions(None, [], 17, "union"), [cell(0, 0)])
        self.assertEqual(combine_regions(None, None, 0, "difference", max_regions=0), [])
        self.assertEqual(combine_regions([], None, 7, "intersection", max_regions=0), [])

    def test_sparse_difference_at_maximum_depth_and_reassembly(self):
        hole = [cell(17, (1 << 49) + 1024)]
        rest = combine_regions(None, hole, 17, "difference", max_regions=119)
        self.assertEqual(len(rest), 7 * 17)
        self.assertEqual(combine_regions(rest, hole, 17, "intersection"), [])
        self.assertEqual(combine_regions(rest, hole, 17, "union", max_regions=1), [cell(0, 0)])
        with self.assertRaisesRegex(WorldError, "max_regions"):
            combine_regions(None, hole, 17, "difference", max_regions=118)

    def test_validation_and_nested_intersection(self):
        a = [cell(2, 20), cell(1, 2), cell(1, 6)]
        b = [cell(2, 18), cell(2, 20), cell(1, 3)]
        self.assertEqual(combine_regions(a, b, 2, "intersection"), [cell(2, 18), cell(2, 20)])
        for left, right, operation, limit in (([], [], "xor", 4), ([], [], "union", True),
                                             ([], [cell(3, 0)], "intersection", 0),
                                             ([cell(1, 8)], [], "union", 0)):
            with self.subTest(left=left, right=right, operation=operation, limit=limit), self.assertRaises(WorldError):
                combine_regions(left, right, 2, operation, max_regions=limit)

    def test_random_adaptive_sets_agree_with_dense_reference(self):
        rng = random.Random(503)
        for _ in range(100):
            selections = []
            for _ in range(2):
                regions = []
                for _ in range(rng.randrange(30)):
                    depth = rng.randint(1, 3)
                    regions.append(cell(depth, rng.randrange(8 ** depth)))
                selections.append(regions)
            a, b = map(lambda regions: rasterize(regions, 3), selections)
            for op, expected in (("union", a | b), ("intersection", a & b), ("difference", a - b)):
                result = combine_regions(*selections, 3, op)
                self.assertEqual(result, normalize_regions(result, 3))
                self.assertEqual(rasterize(result, 3), expected)
