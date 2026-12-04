from importlib.util import find_spec
import os
import unittest

from experiments.paper_backends.native_vdb import NativeMaterialGrid, _layout, query_material


def tree():
    return {"max_depth": 2, "origin_m": [-1., 2., 3.], "root_size_m": 2.,
            "default_leaf_state": "unknown", "nodes": [
                {"depth": 0, "morton": 0, "child_mask": 0b10000011},
                {"depth": 1, "morton": 0, "state": "empty"},
                {"depth": 1, "morton": 1, "state": "solid"},
                {"depth": 1, "morton": 7, "child_mask": 1},
                {"depth": 2, "morton": 56, "state": "boundary", "surface_refs": [0]}]}


class NativeMaterialTests(unittest.TestCase):
    def test_corrupt_mask(self):
        part = tree()
        part["nodes"].pop()
        with self.assertRaisesRegex(ValueError, "missing child"):
            _layout(part)

    @unittest.skipUnless(os.getenv("ANGRID_OPENVDB_PYTHON") or find_spec("openvdb"), "OpenVDB runtime required")
    def test_real_native_batch(self):
        points = [(0, 0, 0), (1, 1, 1), (2, 1, 0), (2, 2, 2), (3, 3, 3), (2, 2, 2)]
        report = query_material(tree(), points)
        self.assertEqual(report["states"], ["empty", "empty", "solid", "boundary", "unknown", "boundary"])
        self.assertEqual((report["source_fills"], report["active_voxels"]), (3, 17))
        self.assertGreater(report["tree_bytes"], 0)
        with self.assertRaisesRegex(ValueError, "in-domain"):
            query_material(tree(), [(4, 1, 1)])

    @unittest.skipUnless(find_spec("openvdb"), "in-process OpenVDB runtime required")
    def test_persistent_grid_and_frame(self):
        grid = NativeMaterialGrid(tree())
        self.assertEqual(tuple(grid.grid.transform.indexToWorld((1, 0, 0))), (-.25, 2.25, 3.25))
        for _ in range(2):
            self.assertEqual(grid.query([(0, 2, 1)])["states"], ["unknown"])
