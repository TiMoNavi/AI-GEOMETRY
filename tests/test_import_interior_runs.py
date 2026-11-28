import unittest
from itertools import product
from unittest.mock import Mock

import numpy as np

from angrid.core.errors import WorldError
from angrid.core.geometry_reads import current_geometry_reads, geometry_read_scope
from angrid.geometry.assets.voxel_assets import _CellSet, _make_octree
from angrid.geometry.io.interior_runs import fill_closed_interior


class ImportInteriorRunsTests(unittest.TestCase):
    def test_nested_void_and_material_island_match_enumerated_nodes_on_every_axis(self):
        for long_axis in range(3):
            with self.subTest(long_axis=long_axis):
                radii = [5, 5, 5]
                radii[long_axis] = 8
                boundary, solid = set(), set()
                ranges = [range(-r, r + 1) for r in radii]
                for point in product(*ranges):
                    distance = max(map(abs, point))
                    if any(abs(v) == r for v, r in zip(point, radii)) or distance in (1, 3):
                        boundary.add(point)
                    elif distance > 3 or distance == 0:
                        solid.add(point)
                refs = {point: [i] for i, point in enumerate(sorted(boundary))}
                origin = np.full(3, -.5)
                tree = _make_octree(_CellSet(boundary, boundary, refs), 1., origin, closed=False)
                expected = _make_octree(_CellSet(boundary | solid, boundary, refs), 1., origin, closed=True)
                topology = Mock()
                topology.classify_clear_point.side_effect = lambda p: "solid" if tuple(p) in solid else "empty"
                with geometry_read_scope():
                    self.assertTrue(fill_closed_interior(tree, boundary, np.zeros(3), 1., topology, "part", 5000))
                    reads = current_geometry_reads.get()
                    self.assertLess(reads.import_solid_runs, len(solid))
                    self.assertGreater(reads.import_solid_leaves, 0)
                self.assertEqual(topology.classify_clear_point.call_count, 3)
                self.assertEqual(tree, expected)

    def test_voxel_budget_and_unknown_material_leave_only_the_boundary_skeleton(self):
        boundary = set(product(range(3), repeat=3)) - {(1, 1, 1)}
        refs = {point: [0] for point in boundary}
        tree = _make_octree(_CellSet(boundary, boundary, refs), 1., np.full(3, -.5), closed=False)
        topology = Mock()
        topology.classify_clear_point.return_value = "unknown"
        self.assertFalse(fill_closed_interior(tree, boundary, np.zeros(3), 1., topology, "part", 100))
        topology.classify_clear_point.return_value = "solid"
        with self.assertRaisesRegex(WorldError, "occupied voxel count"):
            fill_closed_interior(tree, boundary, np.zeros(3), 1., topology, "part", len(boundary))
        self.assertEqual(tree["default_leaf_state"], "unknown")
        self.assertEqual(tree["solid_cells"], 0)
