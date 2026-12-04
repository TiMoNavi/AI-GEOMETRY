import unittest

from experiments.cube_kernel.hybrid import HybridTree
from experiments.cube_kernel.layout import Leaf, PackedTree


def packed(leaves, depth, default):
    return PackedTree.from_leaves(leaves, origin_m=(1, -2, 3), root_size_m=8, max_depth=depth,
                                  default_state=default, asset_ref="synthetic", part_id="brick")


class HybridLayoutTest(unittest.TestCase):
    def test_against_every_packed_address_including_brick_and_coarse_leaf_interiors(self):
        leaves = [Leaf(1, 1, "boundary", (77,)), Leaf(2, 21, "boundary", (22,)),
                  Leaf(3, 5, "boundary", (4, 10)), Leaf(4, 63, "solid"),
                  Leaf(4, 1, "unknown"), Leaf(4, 2, "empty"), Leaf(3, 16, "solid")]
        for default in ("unknown", "empty"):
            source = packed(leaves, 4, default)
            for bits in (2, 3):
                hybrid = HybridTree.from_packed(source, bits)
                for depth in range(5):
                    for code in range(8**depth):
                        p, h = source.resolve(depth, code), hybrid.resolve(depth, code)
                        self.assertEqual((p.depth, p.morton), (h.depth, h.morton))
                        self.assertEqual(source.state(p), hybrid.state(h))
                        self.assertEqual(source.states(p), hybrid.states(h))
                        self.assertEqual(source.face_ids(p), hybrid.face_ids(h))
                        self.assertEqual(source.bounds(p), hybrid.bounds(h))
                        self.assertEqual(tuple(c.morton for c in source.children(p)),
                                         tuple(c.morton for c in hybrid.children(h)))
                self.assertEqual(hybrid.stats()["face_id_count"], 4)
                self.assertEqual(hybrid.stats()["leaf_postings"], 3)

    def test_storage_for_dense_bricks(self):
        for depth in (2, 3):
            leaves = [Leaf(depth, i, "boundary") for i in range(8**depth)]
            tree = HybridTree.from_packed(packed(leaves, depth, "empty"), depth)
            stats = tree.stats()
            self.assertEqual(stats["upper_topology_bytes"], 6)
            self.assertEqual(stats["brick_index_bytes"], (8**depth - 1) // 7)
            self.assertEqual(stats["brick_state_bytes"], (8**depth) // 4)
            self.assertEqual(stats["bricks"], 1)
            self.assertEqual(stats["packed_face_bytes"], 4)
            self.assertEqual(stats["total_buffer_bytes"], stats["packed_topology_bytes"] + 4)
            self.assertEqual(tree.states(tree.root), {"boundary"})
            self.assertEqual(tree.state(tree.root), "branch")

    def test_no_bricks_for_uniform_root_and_depth_one(self):
        for depth in (0, 1, 4):
            source = packed([Leaf(0, 0, "boundary", (12,))], depth, "unknown")
            tree = HybridTree.from_packed(source)
            self.assertEqual(tree.stats()["bricks"], 0)
            cell = tree.resolve(depth, 8**depth - 1)
            self.assertEqual(cell, tree.root)
            self.assertEqual(tree.face_ids(cell), (12,))
        mixed = HybridTree.from_packed(packed([Leaf(1, 0, "solid")], 1, "unknown"))
        self.assertEqual(mixed.stats()["brick_state_bytes"], 2)
        self.assertEqual(mixed.state(mixed.resolve(1, 7)), "unknown")


if __name__ == "__main__":
    unittest.main()
