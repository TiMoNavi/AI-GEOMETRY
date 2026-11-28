"""Stored voxel selections on bound assembly members follow the composed world pose."""

from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.world import read_json


class CellAssemblyChainTests(unittest.TestCase):
    def invoke(self, session, tool, **args):
        reply = session.invoke(tool, args, expected_revision=session.revision)
        self.assertEqual(reply["status"], "ok", reply.get("error"))
        return reply["result"]

    def check_pose(self, session, selections, expected_positions, axis, expected_offset):
        members = self.invoke(session, "geometry-list-children", entity_id="carrier")["children"]
        self.assertEqual({m["id"] for m in members}, set(expected_positions))
        for member in members:
            entity_id = member["id"]
            self.assertEqual(member["parent_id"], "carrier")
            self.assertEqual(member["translation_m"], [1, 0, 0] if entity_id == "left" else [4, 0, 0])
            self.assertEqual(member["world_translation_m"], expected_positions[entity_id])
            measured = self.invoke(session, "geometry-measure-cells", selection=selections[entity_id])
            self.assertEqual(member.get("rotation_axes", [1, 2, 3]), [1, 2, 3])
            self.assertEqual(measured["rotation_axes"], [1, 2, 3] if axis == "x" else [-2, 1, 3])
            self.assertEqual(measured["selection"]["entity_id"], entity_id)
            self.assertEqual(measured["selection"]["asset_ref"], selections[entity_id]["asset_ref"])
            self.assertCountEqual(measured["selection"]["regions"], selections[entity_id]["regions"])
            self.assertEqual(measured["translation_m"], expected_positions[entity_id])
            self.assertEqual(measured["volume_interval_m3"], [.75 ** 3] * 2)
            self.assertEqual(measured["source_triangle_reads"], 0)

        pair = {"moving": selections["left"], "fixed": selections["right"]}
        aligned = self.invoke(session, "geometry-align-cells", **pair, axis=axis)
        self.assertEqual(aligned["translation_interval_m"], [expected_offset] * 2)
        clearance = self.invoke(session, "geometry-measure-cell-clearance", **pair)
        self.assertEqual(clearance["distance_interval_m"], [2.25] * 2)
        self.assertEqual(clearance["interference"]["status"], "separated")
        self.assertEqual(clearance["source_triangle_reads"], 0)

    def test_selected_child_rotates_once_then_group_translates_and_reopens(self):
        with TemporaryDirectory() as directory:
            path = Path(directory, "assembly.sqlite")
            with closing(Session(read_json(EMPTY_WORLD), db_path=path)) as session:
                asset = self.invoke(session, "geometry-create-plate", width_m=1, depth_m=1,
                                    thickness_m=1, voxel_size_m=.125)
                self.invoke(session, "geometry-create-assembly", entity_id="carrier", base_version=0,
                            translation_m=[2, -1, 1])
                placements = {"left": [3, -1, 1], "right": [6, -1, 1]}
                selections = {}
                for entity_id, position in placements.items():
                    self.invoke(session, "instantiate_geometry_asset", base_version=session.world["version"],
                                entity_id=entity_id, asset_ref=asset["asset_ref"], translation_m=position)
                    root = {"entity_id": entity_id, "part_id": "plate"}
                    selected = self.invoke(session, "geometry-select-cells", selection=root,
                                           depth=3, states=["solid"])
                    selections[entity_id] = selected["selection"]
                    self.assertTrue(selections[entity_id]["regions"])
                    self.invoke(session, "geometry-reparent-entity", base_version=session.world["version"],
                                entity_id=entity_id, parent_id="carrier", keep_world=True)
                self.check_pose(session, selections, placements, "x", 3)

                # Include one child explicitly as well as the carrier. A second
                # application to that child would change its distance to its sibling.
                self.invoke(session, "geometry-rotate", base_version=session.world["version"],
                            ids=["carrier", "left"], axis="z", angle_deg=90, pivot_m=[2, -1, 1])
                rotated = {"left": [2, 0, 1], "right": [2, 3, 1]}
                self.check_pose(session, selections, rotated, "y", 3)
                self.invoke(session, "translate", base_version=session.world["version"],
                            ids=["carrier"], delta=[4, -2, 1], unit="m")
                moved = {"left": [6, -2, 2], "right": [6, 1, 2]}
                self.check_pose(session, selections, moved, "y", 3)

            with closing(Session(read_json(EMPTY_WORLD), db_path=path)) as reopened:
                self.check_pose(reopened, selections, moved, "y", 3)
