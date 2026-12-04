import unittest

from experiments.paper_backends.brick import BrickTree


class BrickTests(unittest.TestCase):
    def test_explicit_node_identity_across_upper_and_brick_levels(self):
        nodes = [{"depth": 0, "morton": 0, "child_mask": 0b10000001},
                 {"depth": 1, "morton": 0, "state": "unknown"},
                 {"depth": 1, "morton": 7, "child_mask": 0b10000010},
                 {"depth": 2, "morton": 57, "state": "boundary", "surface_refs": []},
                 {"depth": 2, "morton": 63, "child_mask": 1},
                 {"depth": 3, "morton": 504, "child_mask": 2},
                 {"depth": 4, "morton": 4033, "state": "boundary", "surface_refs": [5, 7, 11]}]
        expected = {(n["depth"], n["morton"]): {k: v for k, v in n.items() if k not in ("depth", "morton")}
                    for n in nodes}
        for bits in (0, 2, 3):
            tree = BrickTree({"nodes": nodes, "max_depth": 4}, bits)
            for level in range(5):
                for key in range(8**level):
                    self.assertEqual(tree.read(level, key), expected.get((level, key)))
            tree.read(4, 4033)["surface_refs"].clear()
            self.assertEqual(tree.read(4, 4033)["surface_refs"], [5, 7, 11])

    def test_coarse_root_has_no_stored_children(self):
        for depth in (0, 1, 17):
            for bits in (0, 2, 3):
                tree = BrickTree({"nodes": [{"depth": 0, "morton": 0, "state": "solid"}], "max_depth": depth}, bits)
                self.assertEqual(tree.read(0, 0), {"state": "solid"})
                if depth:
                    self.assertIsNone(tree.read(depth, 8**depth - 1))
                self.assertEqual(tree.stats["bricks"], 0)

    def test_bad_masks(self):
        with self.assertRaisesRegex(ValueError, "missing"):
            BrickTree({"nodes": [{"depth": 0, "morton": 0, "child_mask": 3}], "max_depth": 2})
