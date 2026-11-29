from pathlib import Path
from itertools import product
import unittest

import numpy as np
from scipy.spatial.transform import Rotation

from angrid.application.session import Session
from angrid.persistence.records import replay
from angrid.core.world import read_json


EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "m1"
ROOM_PARTS = [
    "C001", "C002", "C003", "C004", "C005", "C006", "C007",
    "C011", "C012", "C020", "C021", "C030", "C031", "C040",
]


class PivotRotationTests(unittest.TestCase):
    def call(self, name, **args):
        response = self.session.invoke(name, args, expected_revision=self.session.revision)
        self.assertEqual(response["status"], "ok", response.get("error"))
        return response["result"]

    def test_competition_room_rotates_about_its_floor_corner(self):
        self.session = Session(read_json(EXAMPLES / "empty.json"))
        self.addCleanup(self.session.close)
        ref = self.call("import_model", source_path="GLTF/AI_Geometry_Input.glb",
                        voxel_size_m=.25, part_ids=ROOM_PARTS)["asset_ref"]
        self.call("instantiate_geometry_asset", base_version=0, asset_ref=ref, entity_id="room",
                  translation_m=[4, -3, 2])
        before_step = self.session.head

        def bounds(name, **snapshot):
            return self.call("query_entity_bounds", entity_id="room", part_id=name, **snapshot)

        def distances():
            measured = []
            for part_id in ("C011", "C020", "C030"):
                result = self.call("query_entity_relation", entity_a_id="room", entity_b_id="room",
                                   part_a_id="C040", part_b_id=part_id, query_options={
                                       "source_policy": "source_surface", "epsilon_m": 1e-6,
                                       "max_cells": 100000, "triangle_budget": 100000,
                                   })
                low, high = result["distance_interval_m"]
                self.assertLess(high - low, 1e-6)
                measured.append(high)
            return measured

        original = {part: bounds(part) for part in ROOM_PARTS}
        floor = original["C001"]["source_geometry_bounds_world_m"]
        pivot = [floor["min"][0], floor["min"][1], floor["max"][2]]
        # Follow a chair octant at the same local Morton address in both poses.
        address = {"entity_id": "room", "part_id": "C040", "depth": 1, "morton": 0}
        region = self.call("resolve_region", **address)
        initial_distances = distances()

        self.call("geometry-rotate", base_version=1, ids=["room"], pivot_m=pivot, axis="z", angle_deg=90)

        def check_quarter_turn(before, after):
            lo, hi = before["min"], before["max"]
            x, y, _ = pivot
            np.testing.assert_allclose(after["min"], [x - (hi[1] - y), y + (lo[0] - x), lo[2]],
                                       atol=1e-12, rtol=0)
            np.testing.assert_allclose(after["max"], [x - (lo[1] - y), y + (hi[0] - x), hi[2]],
                                       atol=1e-12, rtol=0)

        for name in ROOM_PARTS:
            with self.subTest(part_id=name):
                rotated = bounds(name)
                for basis in ("source_geometry", "occupied_representation"):
                    local_key, world_key = f"{basis}_bounds_local_m", f"{basis}_bounds_world_m"
                    self.assertEqual(original[name][local_key], rotated[local_key])
                    check_quarter_turn(original[name][world_key], rotated[world_key])
        rotated_region = self.call("resolve_region", **address)
        for key in ("depth", "morton", "node", "local_bounds_m"):
            self.assertEqual(rotated_region[key], region[key])
        check_quarter_turn(region["world_bounds_m"], rotated_region["world_bounds_m"])
        self.assertEqual(self.call("state_read")["world"]["entities"][0]["geometry_ref"], ref)
        np.testing.assert_allclose(initial_distances, [.469970, 2.276666, 3.801856], atol=1e-6, rtol=0)
        np.testing.assert_allclose(distances(), initial_distances, atol=1e-6, rtol=0)
        historical = bounds("C040", branch="main", step=before_step)
        self.assertEqual(historical, original["C040"])
        self.call("geometry-rotate", base_version=2, ids=["room"], pivot_m=pivot, axis="z", angle_deg=35)
        np.testing.assert_allclose(distances(), initial_distances, atol=1e-6, rtol=0)

    def test_twenty_degrees_about_oblique_world_axis(self):
        self.session = Session(read_json(EXAMPLES / "offset.json"))
        self.addCleanup(self.session.close)
        bounds = self.call("query_entity_bounds", entity_id="offset-cube")["source_geometry_bounds_world_m"]
        corners = np.array(list(product(*zip(bounds["min"], bounds["max"]))))
        pivot = np.array([-2., 3., .5])
        direction = np.array([2., -3., 1.])
        rotation = Rotation.from_rotvec(np.radians(20) * direction / np.linalg.norm(direction))
        rotated = rotation.apply(corners - pivot) + pivot
        self.call("geometry-rotate", base_version=0, ids=["offset-cube"], pivot_m=pivot.tolist(),
                  axis=direction.tolist(), angle_deg=20)
        result = self.call("query_entity_bounds", entity_id="offset-cube")["source_geometry_bounds_world_m"]
        np.testing.assert_allclose(result["min"], rotated.min(axis=0), rtol=0, atol=1e-12)
        np.testing.assert_allclose(result["max"], rotated.max(axis=0), rtol=0, atol=1e-12)

    def test_parent_and_selected_descendant_rotate_once_and_support_inverse(self):
        self.session = Session(read_json(EXAMPLES / "offset.json"))
        self.addCleanup(self.session.close)
        self.call("geometry-create-assembly", entity_id="group", translation_m=[3, 2, -1], base_version=0)
        self.call("geometry-reparent-entity", entity_id="offset-cube", parent_id="group", base_version=1)
        ids = ["group", "offset-cube"]

        def cube():
            return self.call("query_entity_bounds", entity_id="offset-cube")["source_geometry_bounds_world_m"]

        original = cube()
        pivot = [1, -2, .5]
        self.call("geometry-rotate", base_version=2, ids=ids, pivot_m=pivot, axis="x", angle_deg=-90)
        lo, hi = original["min"], original["max"]
        self.assertEqual(cube(), {"min": [lo[0], -2 + (lo[2] - .5), .5 - (hi[1] + 2)],
                                  "max": [hi[0], -2 + (hi[2] - .5), .5 - (lo[1] + 2)]})
        self.call("geometry-rotate", base_version=3, ids=["group"], pivot_m=pivot, axis="x", angle_deg=90)
        self.assertEqual(cube(), original)
        self.assertEqual(replay(self.session.record)[0], self.session.world)

    def test_invalid_rotation_and_stale_write_are_atomic(self):
        self.session = Session(read_json(EXAMPLES / "offset.json"))
        self.addCleanup(self.session.close)
        args = {"base_version": 0, "ids": ["offset-cube"], "pivot_m": [0, 0, 0],
                "axis": "y", "angle_deg": 90}
        before = self.call("state_read")["world"]
        for invalid in ({"base_version": 99}, {"ids": ["offset-cube", "missing"]}, {"axis": "u"},
                        {"pivot_m": [0, 0]}, {"axis": [0, 0, 0]}, {"angle_deg": "twenty"}):
            with self.subTest(invalid=invalid):
                response = self.session.invoke("geometry-rotate", {**args, **invalid},
                                               expected_revision=self.session.revision)
                self.assertEqual(response["status"], "failed")
                self.assertEqual(self.call("state_read")["world"], before)
        self.call("geometry-rotate", **args)
        self.assertEqual(self.call("query_entity_bounds", entity_id="offset-cube")["source_geometry_bounds_world_m"],
                         {"min": [1.75, -.75, -.875], "max": [2, -.5, -.625]})


class PivotPrecisionTests(unittest.TestCase):
    def test_shifting_oblique_pivot_along_axis_preserves_pose(self):
        from angrid.geometry.editing.operations import rotate

        world = read_json(EXAMPLES / "offset.json")
        axis = [1, 2, 3]
        for translation in ([0, 0, 0], [1e16, 2e16, 3e16], [.125, -.5, 1.]):
            world["entities"][0]["translation_m"] = translation
            around_origin = rotate(world, 0, ["offset-cube"], [0, 0, 0], axis, 20)
            around_distant = rotate(world, 0, ["offset-cube"], [1e16, 2e16, 3e16], axis, 20)
            self.assertEqual(around_distant, around_origin)
            if translation != [.125, -.5, 1.]:
                self.assertEqual(around_origin["entities"][0]["translation_m"], translation)

    def test_reparent_near_zero_under_rotated_parent(self):
        from angrid.geometry.editing.operations import create_assembly, rotate, reparent_entity
        from angrid.core.world import world_poses

        world = read_json(EXAMPLES / "offset.json")
        world["entities"][0]["translation_m"] = [0, 0, 1e-18]
        world = create_assembly(world, 0, "parent", [-2.34, 2.3, 3.2])
        world = rotate(world, 1, ["parent"], [0, 0, 0], [1, 2, 3], 20)
        world = reparent_entity(world, 2, "offset-cube", "parent", keep_world=True)
        axes, position = world_poses(world)["offset-cube"]
        np.testing.assert_allclose(axes, np.eye(3), rtol=0, atol=1e-15)
        np.testing.assert_allclose(position, [0, 0, 1e-18], rtol=0, atol=2e-15)


if __name__ == "__main__":
    unittest.main()
