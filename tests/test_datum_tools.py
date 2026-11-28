"""Exercise datum transforms and constraint residuals through the workbench and MCP."""

import asyncio
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

import numpy as np

from angrid.application.session import Session
from angrid.core.world import read_json
from angrid.transport.server import create_server
from tests.test_mcp import EXAMPLES, call_operation, describe_operation, mcp_client


TRANSFORM = "geometry-transform-datum"
MEASURE = "geometry-measure-constraint"


class DatumToolTests(unittest.TestCase):
    def setUp(self):
        self.session = Session(read_json(EXAMPLES / "empty.json"))
        self.addCleanup(self.session.close)

    def read(self, name, **args):
        reply = self.session.invoke(name, args)
        self.assertEqual(reply["status"], "ok", reply.get("error"))
        return reply["result"]

    def write(self, name, **args):
        reply = self.session.invoke(name, {"base_version": self.session.world["version"], **args},
                                    expected_revision=self.session.revision)
        self.assertEqual(reply["status"], "ok", reply.get("error"))

    def rotated_assembly(self):
        self.write("geometry-create-assembly", entity_id="parent", translation_m=[10, -4, 1])
        self.write("geometry-create-assembly", entity_id="child", parent_id="parent", translation_m=[2, 3, 4])
        before_rotation = self.session.head
        self.write("geometry-rotate", ids=["parent"], pivot_m=[10, -4, 1], axis="z", angle_deg=90)
        return before_rotation

    def test_nested_frames_history_and_round_trip(self):
        before_rotation = self.rotated_assembly()
        history = self.read("history_read")
        revision = self.session.revision
        point = {"kind": "point", "point_m": [1, 0, 0]}
        direction = {"kind": "direction", "direction": [1, 0, 0]}
        plane = {"kind": "plane", "point_m": [1, 0, 0], "normal": [1, 0, 0]}
        for datum, expected in (
            (point, {"point_m": [7, -1, 5]}),
            (direction, {"direction": [0, 1, 0]}),
            (plane, {"point_m": [7, -1, 5], "normal": [0, 1, 0]}),
        ):
            with self.subTest(kind=datum["kind"]):
                world = self.read(TRANSFORM, datum=datum, source_entity_id="child")["datum"]
                self.assertEqual(world["kind"], datum["kind"])
                recovered = self.read(TRANSFORM, datum=world, target_entity_id="child")["datum"]
                for key, coordinates in expected.items():
                    np.testing.assert_allclose(world[key], coordinates, rtol=0, atol=1e-12)
                    np.testing.assert_allclose(recovered[key], datum[key], rtol=0, atol=1e-12)

        in_parent = self.read(TRANSFORM, datum=point, source_entity_id="child", target_entity_id="parent")
        np.testing.assert_allclose(in_parent["datum"]["point_m"], [3, 3, 4], rtol=0, atol=1e-12)
        historical = self.read(TRANSFORM, datum=point, source_entity_id="child", branch="main", step=before_rotation)
        self.assertEqual(historical["step"], before_rotation)
        np.testing.assert_allclose(historical["datum"]["point_m"], [13, -1, 5], rtol=0, atol=1e-12)
        self.assertEqual(self.read("history_read"), history)
        self.assertEqual(self.session.revision, revision)

    def test_constraint_across_frames_uses_oriented_normal_in_second_frame(self):
        before_rotation = self.rotated_assembly()
        first = {"kind": "point", "point_m": [7, -4, 5]}
        second = {"kind": "plane", "point_m": [0, 0, 0], "normal": [1, 0, 0]}
        args = {"first": first, "second": second, "relation": "point_plane_offset",
                "second_entity_id": "child", "target_offset_m": -1.5}
        history = self.read("history_read")
        revision = self.session.revision
        # In world coordinates the rotated plane is y=-2, with its normal pointing along +Y.
        measured = self.read(MEASURE, **args)
        self.assertEqual(measured["second_entity_id"], "child")
        self.assertEqual(measured["evidence_basis"], "declared_analytic_datums")
        self.assertAlmostEqual(measured["signed_offset_m"], -2)
        self.assertAlmostEqual(measured["distance_residual_m"], .5)
        np.testing.assert_allclose(measured["witness"]["anchor_m"], [-2, 0, 0], rtol=0, atol=1e-12)
        np.testing.assert_allclose(measured["witness"]["projected_point_m"], [0, 0, 0], rtol=0, atol=1e-12)
        historical = self.read(MEASURE, **args, branch="main", step=before_rotation)
        self.assertAlmostEqual(historical["distance_residual_m"], 3.5)
        perpendicular = self.read(MEASURE, first={"kind": "axis", "point_m": [0, 0, 0], "direction": [1, 0, 0]},
                                  first_entity_id="child", second={"kind": "direction", "direction": [1, 0, 0]},
                                  relation="perpendicular")
        self.assertAlmostEqual(perpendicular["angle_residual_deg"], 0)
        self.assertEqual(self.read("history_read"), history)
        self.assertEqual(self.session.revision, revision)

    def test_invalid_datums_frames_and_relations_do_not_edit_history(self):
        point = {"kind": "point", "point_m": [0, 0, 0]}
        plane = {"kind": "plane", "point_m": [0, 0, 0], "normal": [0, 0, 1]}
        state = self.read("state_read")
        revision = self.session.revision
        for name, args in (
            (TRANSFORM, {"datum": point, "source_entity_id": "missing"}),
            (TRANSFORM, {"datum": {"kind": "plane", "point_m": [0, 0, 0], "normal": [0, 0, 0]}}),
            (TRANSFORM, {"datum": {"kind": "point", "point_m": [1, 2]}}),
            (MEASURE, {"first": point, "second": point, "relation": "coplanar"}),
            (MEASURE, {"first": point, "second": plane, "relation": "point_plane_offset", "target_offset_m": True}),
        ):
            with self.subTest(name=name, args=args):
                response = self.session.invoke(name, args)
                self.assertEqual(response["status"], "failed")
                self.assertEqual(response["error_code"], "invalid_arguments")
        self.assertEqual(self.read("state_read"), state)
        self.assertEqual(self.session.revision, revision)


@unittest.skipUnless(find_spec("mcp"), "install the optional MCP SDK to exercise stdio")
class DatumMCPTests(unittest.TestCase):
    def test_discover_describe_and_execute_read_only_tools(self):
        with TemporaryDirectory() as directory:
            with create_server(db_path=Path(directory) / "workbench.sqlite3") as server:
                thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .01})
                thread.start()
                try:
                    asyncio.run(self.exercise(f"http://127.0.0.1:{server.server_port}"))
                finally:
                    server.shutdown()
                    thread.join()

    async def exercise(self, url):
        point = {"kind": "point", "point_m": [1, 2, 3]}
        async with mcp_client(url) as client:
            for name, query in ((TRANSFORM, "局部坐标转世界坐标"), (MEASURE, "两个面是否共面")):
                search = await client.call_tool("search_tools", {"query": query, "limit": 1})
                self.assertFalse(search.isError, search.content)
                self.assertEqual(search.structuredContent["tools"][0]["name"], name)
                descriptor = await describe_operation(client, name)
                self.assertTrue(descriptor.annotations.readOnlyHint)
            converted = await call_operation(client, TRANSFORM, {"datum": point})
            self.assertFalse(converted.isError, converted.content)
            self.assertEqual(converted.structuredContent["result"]["datum"], point)
            measured = await call_operation(client, MEASURE, {
                "first": point, "second": {"kind": "point", "point_m": [4, 6, 3]}, "relation": "coincident_points"})
            self.assertFalse(measured.isError, measured.content)
            self.assertAlmostEqual(measured.structuredContent["result"]["distance_residual_m"], 5)
