import unittest

from experiments.cube_kernel.layout import Leaf, PackedTree


def make(leaves=(), *, default="empty", depth=3):
    return PackedTree.from_leaves(leaves, origin_m=(1, -5, 0), root_size_m=8, max_depth=depth,
                                  default_state=default, asset_ref="test:cube", part_id="P")


class LayoutTest(unittest.TestCase):
    def test_full_grid_matches_neutral_leaf_oracle(self):
        leaves = (Leaf(1, 1, "solid"), Leaf(2, 0, "unknown"), Leaf(2, 2, "empty"),
                  Leaf(3, 21 * 8 + 4, "boundary", (0, 12, 69)), Leaf(2, 63, "boundary"))
        for default in ("unknown", "empty"):
            tree = make(leaves, default=default)
            for code in range(8**3):
                with self.subTest(default=default, code=code):
                    match = next((r for r in leaves if code >> (3 * (3-r.depth)) == r.morton), None)
                    state = match.state if match else default
                    cell = tree.resolve(3, code)
                    self.assertEqual(tree.state(cell), state)
                    self.assertEqual(tree.face_ids(cell), match.face_ids if match else ())
                    self.assertEqual(tree.states(cell), {state})
                    scale = 1 << (3 - cell.depth)
                    coords = [sum(((code >> (3 * k + ax)) & 1) << k for k in range(3))
                              for ax in range(3)]
                    lo, hi = tree.bounds(cell)
                    for j, origin in enumerate(tree.origin_m):
                        self.assertEqual(lo[j], origin + (coords[j] // scale) * scale)
                        self.assertEqual(hi[j], lo[j] + scale)
            self.assertEqual(tree.states(tree.root), {"solid", "empty", "boundary", "unknown"})
            for c in tree.children(tree.root):
                if tree.state(c) == "branch":
                    self.assertEqual(tree.states(c), frozenset().union(*(tree.states(k) for k in tree.children(c))))

    def test_uniform_coarsening_and_empty_tree(self):
        tree = make(Leaf(2, n, "solid") for n in range(64))
        self.assertEqual(tree.resolve(3, 13), tree.root)
        self.assertEqual(tree.state(tree.root), "solid")
        self.assertEqual(tree.stats()["packed_topology_bytes"], 6)
        self.assertEqual(tree.children(tree.root), ())
        self.assertEqual(tree.bounds(tree.root), ((1, -5, 0), (9, 3, 8)))
        empty = make(depth=0, default="unknown")
        self.assertEqual(empty.state(empty.root), "unknown")

    def test_boundary_keeps_its_own_face_ids(self):
        samples = [Leaf(1, i, "boundary", (i, 16 + i)) for i in range(8)]
        tree = make(samples)
        self.assertEqual(tree.states(tree.root), {"boundary"})
        self.assertEqual(tree.state(tree.root), "branch")
        for i in range(8):
            self.assertEqual(tree.face_ids(tree.resolve(3, i * 64)), samples[i].face_ids)
        self.assertEqual(tree.stats(), {"explicit_nodes": 9, "branches": 1, "leaf_postings": 8,
                                        "face_id_count": 16, "packed_topology_bytes": 54,
                                        "packed_face_bytes": 132})

    def test_logical_reader_and_rank(self):
        head = dict(origin_m=(1, -5, 0), root_size_m=8, max_depth=3, default_leaf_state="unknown")
        nodes = {(0, 0): {"child_mask": 0x84}, (1, 2): {"state": "empty"},
                 (1, 7): {"state": "boundary", "surface_refs": [12, 15]}}
        tree = PackedTree.from_logical_tree(head, lambda d, m: nodes.get((d, m)), asset_ref="X", part_id="Y")
        self.assertEqual([c.slot for c in tree.children(tree.root)], [-1,-1,1,-1,-1,-1,-1,2])
        self.assertEqual(tree.face_ids(tree.resolve(1, 7)), (12, 15))
        del nodes[1, 7]
        with self.assertRaisesRegex(ValueError, "missing"):
            PackedTree.from_logical_tree(head, lambda d, m: nodes.get((d, m)), asset_ref="X", part_id="Y")

    def test_invalid_and_snapshot_handling(self):
        for leaves in [(Leaf(1, 1, "solid"), Leaf(2, 10, "empty")),
                       (Leaf(0, 0, "empty"), Leaf(0, 0, "empty")),
                       (Leaf(0, 0, "unknown", (42,)),), (Leaf(1, 8, "solid"),),
                       (Leaf(0, 0, "boundary", (-1,)),)]:
            with self.assertRaises(ValueError):
                make(leaves)
        tree = make()
        with self.assertRaisesRegex(ValueError, "different tree"):
            tree.state(make().root)
        with self.assertRaises(ValueError):
            tree.resolve(3, 512)


if __name__ == "__main__":
    unittest.main()
