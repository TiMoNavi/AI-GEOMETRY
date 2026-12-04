from fractions import Fraction
from random import Random
import unittest

from experiments.cube_kernel.layout import Leaf, PackedTree
from experiments.cube_kernel.query import clearance_at_least


def tree(leaves=(), *, default="empty", depth=1, size=2):
    return PackedTree.from_leaves(leaves, origin_m=(0, 0, 0), root_size_m=size,
                                  max_depth=depth, default_state=default, asset_ref="fixture", part_id="body")


def brute_sq(code_a, code_b, translation):
    distance = Fraction(0)
    for axis, offset in enumerate(translation):
        a = (code_a >> axis) & 1
        b = ((code_b >> axis) & 1) + offset
        distance += max(Fraction(0), abs(a - b) - 1) ** 2
    return distance


class ClearanceTests(unittest.TestCase):
    def test_threshold_equality_without_binary_roundoff(self):
        a = tree([Leaf(0, 0, "solid")], size=1)
        for shift, status in [("1.0999", "excluded"), ("1.1000", "certified"), ("1.1001", "certified")]:
            report = clearance_at_least(a, a, "0.1", translation_b=(shift, 0, 0))
            self.assertEqual(report["status"], status)
            self.assertEqual(Fraction(report["lower_sq_m2"]), (Fraction(shift) - 1) ** 2)
            if status == "excluded":
                pts = report["witness"]["points_m"]
                self.assertEqual(pts, [["1", "0", "0"], [str(Fraction(shift)), "0", "0"]])
        touching = clearance_at_least(a, a, 0, translation_b=(1, 0, 0))
        self.assertEqual(touching["status"], "certified")

    def test_unknown_boundary_and_empty_are_distinct(self):
        a = tree([Leaf(0, 0, "solid")])
        for b in (tree(default="unknown"), tree([Leaf(0, 0, "boundary", (1, 2))])):
            report = clearance_at_least(a, b, 1, record_proof=True)
            self.assertEqual((report["status"], report["reason"]), ("unresolved", "boundary_or_unknown"))
            self.assertIsNone(report["upper_sq_m2"])
            self.assertEqual(report["terminal_cover"][0]["pair"], [[0, 0], [0, 0]])
        empty = clearance_at_least(a, tree(), 100)
        self.assertEqual((empty["status"], empty["reason"]), ("certified", "empty_material_cover"))

    def test_best_first_prunes_and_carries_unexpanded_bounds(self):
        a = tree([Leaf(1, 0, "solid"), Leaf(1, 1, "solid")])
        far = clearance_at_least(a, a, 3, translation_b=(5, 0, 0), max_visits=0, record_proof=True)
        self.assertEqual(far["counts"]["popped"], 0)
        self.assertEqual(far["counts"]["pruned_bound"], 1)
        self.assertEqual(far["frontier"], [{"pair": [[0, 0], [0, 0]], "lower_sq_m2": "9"}])
        for budget in (0, 1):
            page = clearance_at_least(a, a, 1, max_visits=budget, record_proof=True)
            self.assertEqual(page["status"], "unresolved")
            self.assertEqual(page["reason"], "visit_budget")
            self.assertEqual(page["counts"]["popped"], budget)
            self.assertEqual(page["lower_sq_m2"], "0")
            self.assertGreater(len(page["frontier"]), 0)
        self.assertEqual(clearance_at_least(a, a, 1)["status"], "excluded")

    def test_resolution_limit_does_not_hide_later_counterexample(self):
        a = tree([Leaf(1, 0, "boundary", (1,)), Leaf(1, 1, "solid")])
        r = clearance_at_least(a, a, 1)
        self.assertEqual(r["status"], "excluded")
        self.assertGreater(r["counts"]["resolution_pairs"], 0)
        self.assertEqual(r["witness"]["pair"], [[1, 1], [1, 1]])

    def test_certificates_account_for_the_full_pair_domain(self):
        a = tree([Leaf(1, 0, "solid"), Leaf(1, 4, "unknown")])
        b = tree([Leaf(1, 1, "boundary", (9,)), Leaf(1, 6, "solid")])
        for budget in (0, 1, 4, 40):
            r = clearance_at_least(a, b, "1.1", max_visits=budget, record_proof=True)
            seen = set()
            for item in r["terminal_cover"] + r["frontier"]:
                parts = [range(8) if depth == 0 else (key,) for depth, key in item["pair"]]
                pairs = {(i, j) for i in parts[0] for j in parts[1]}
                self.assertTrue(seen.isdisjoint(pairs))
                seen.update(pairs)
            self.assertEqual(len(seen), 64)

    def test_three_valued_decisions_match_dense_oracle(self):
        rng = Random(118)
        for _ in range(40):
            sides = [[rng.choice(("empty", "solid", "boundary", "unknown")) for i in range(8)] for j in range(2)]
            trees = [tree([Leaf(1, i, state) for i, state in enumerate(side)]) for side in sides]
            move = (Fraction(rng.randrange(8), 2), Fraction(-1, 2), 0)
            choices = [(brute_sq(i, j, move), x == y == "solid")
                       for i, x in enumerate(sides[0]) for j, y in enumerate(sides[1])
                       if x != "empty" and y != "empty"]
            for threshold in (Fraction(1, 4), Fraction(1), Fraction(2)):
                close = [witness for dist, witness in choices if dist < threshold**2]
                expect = "excluded" if any(close) else "unresolved" if close else "certified"
                r = clearance_at_least(*trees, threshold, translation_b=move)
                self.assertEqual(r["status"], expect)
                if choices:
                    self.assertLessEqual(Fraction(r["lower_sq_m2"]), min(v for v, _ in choices))


if __name__ == "__main__":
    unittest.main()
