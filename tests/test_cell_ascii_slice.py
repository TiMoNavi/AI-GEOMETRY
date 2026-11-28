"""Verify text slice orientation and the distinction between occupancy and missing evidence."""

from contextlib import closing
import unittest

from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.errors import WorldError
from angrid.core.world import read_json
from angrid.geometry.queries.cell_ascii_slice import ascii_cell_slice
from angrid.geometry.queries.cell_selection import walk_selection


class AsciiSliceTests(unittest.TestCase):
    def setUp(self):
        self.tree = {"origin_m": [2, 4, 8], "root_size_m": 1, "max_depth": 2, "default_leaf_state": "empty"}
        self.nodes = {(0, 0): {"child_mask": 0b1011}, (1, 0): {"state": "solid"},
                      (1, 1): {"state": "boundary"}, (1, 3): {"state": "unknown"}}

    def grid(self, *, axis="z", pos=8.25, depth=1, regions=None, max_nodes=64, states=None):
        walk = walk_selection(self.tree, lambda d, m: self.nodes[(d, m)], regions, max_nodes,
                              stop_depth=depth, slice_m=pos, slice_axis=axis, accepted_states=states)
        return ascii_cell_slice(self.tree, walk, depth)

    def test_orients_all_axes_and_includes_root_top(self):
        for axis, pos, expected, directions, center in (
            ("z", 8.25, [".?", "#~"], ("+x", "-y"), [2.25, 4.75, 8.25]),
            ("x", 2.75, ["..", "~?"], ("+y", "-z"), [2.75, 4.25, 8.75]),
            ("y", 4.25, ["..", "#~"], ("+x", "-z"), [2.25, 4.25, 8.75]),
            ("z", 9., ["..", ".."], ("+x", "-y"), [2.25, 4.75, 9.]),
        ):
            grid = self.grid(axis=axis, pos=pos)
            self.assertEqual((grid["rows"], grid["first_pixel_center_m"]), (expected, center))
            self.assertEqual((grid["column_direction"], grid["row_direction"]), directions)
        self.assertEqual(self.grid(pos=7.99)["rows"], [])

    def test_unread_filtered_unselected_mixed_and_coarse_boundary_remain_distinct(self):
        diagonal = [{"depth": 1, "morton": m} for m in (0, 3)]
        self.assertEqual(self.grid(regions=diagonal, max_nodes=2)["rows"], ["_!", "#_"])
        self.assertEqual(self.grid(regions=diagonal, states={"solid"})["rows"], ["_/", "#_"])
        self.assertEqual(self.grid(depth=0)["rows"], ["+"])
        self.assertEqual(self.grid(depth=2)["rows"], ["..??", "..??", "##::", "##::"])
        self.assertEqual(self.grid(depth=0, regions=[{"depth": 2, "morton": 12}])["rows"], ["?"])
        self.tree["max_depth"] = 7
        with self.assertRaisesRegex(WorldError, "128 x 128"):
            self.grid(depth=7)

    def test_public_tool_reads_local_box_at_historical_pose(self):
        with closing(Session(read_json(EMPTY_WORLD))) as session:
            def call(name, **args):
                reply = session.invoke(name, args, expected_revision=session.revision)
                self.assertEqual(reply["status"], "ok", reply.get("error"))
                return reply["result"]

            plate = call("geometry-create-plate", width_m=1, depth_m=1, thickness_m=1, voxel_size_m=.125)
            call("instantiate_geometry_asset", base_version=0, asset_ref=plate["asset_ref"],
                 entity_id="plate", translation_m=[2, 3, 4])
            call("translate", base_version=1, ids=["plate"], delta=[10, 0, 0], unit="m")
            args = {"selection": {"entity_id": "plate", "part_id": "plate"}, "depth": 3,
                    "slice_axis": "z", "slice_m": .5, "local_box_m": [[.26, .26, .49], [.49, .49, .51]],
                    "branch": "main", "step": 1}
            default = call("geometry-select-cells", **args)
            result = call("geometry-select-cells", format="ascii", **args)
            grid = result["ascii_slice"]
            self.assertEqual(grid["rows"], ["##", "##"])
            self.assertEqual(grid["first_pixel_center_m"], [.3125, .4375, .5])
            self.assertEqual((grid["cell_size_m"], result["translation_m"]), (.125, [2, 3, 4]))
            self.assertEqual(result["subject"]["asset_ref"], plate["asset_ref"])
            self.assertEqual(result["world_version"], 1)
            self.assertEqual(result["traversal"], default["traversal"])
            self.assertNotIn("cells", result)
            self.assertNotIn("ascii_slice", default)
