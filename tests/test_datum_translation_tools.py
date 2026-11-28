"""Check single-axis translation candidates against independent workbench measurements."""

import asyncio
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from angrid.application.session import Session
from angrid.core.world import read_json
from angrid.transport.server import create_server
from tests.test_mcp import EXAMPLES, call_operation, describe_operation, mcp_client


SOLVE = "geometry-solve-translation"


def constraint(normal, offset=0):
    return {"point_m": [0, 0, 0], "plane": {"kind": "plane", "point_m": [0, 0, 0], "normal": normal},
            "target_offset_m": offset}


class TranslationToolTests(unittest.TestCase):
    def setUp(self):
        self.session = Session(read_json(EXAMPLES / "empty.json"))
        self.addCleanup(self.session.close)

    def call(self, name, **args):
        reply = self.session.invoke(name, args, expected_revision=self.session.revision)
        self.assertEqual(reply["status"], "ok", reply.get("error"))
        return reply["result"]

    def test_measured_plates_solve_commit_remeasure_and_read_old_snapshot(self):
        asset = self.call("geometry-create-plate", width_m=.25, depth_m=.25, thickness_m=.125, voxel_size_m=.125)
        for entity_id, z in (("moving", 0), ("fixed", 2)):
            self.call("instantiate_geometry_asset", asset_ref=asset["asset_ref"], entity_id=entity_id,
                      translation_m=[0, 0, z], base_version=self.session.world["version"])

        def top_plane(entity_id):
            region = {"entity_id": entity_id, "part_id": "plate"}
            survey = self.call("geometry-survey-surface-levels", **region, axis="z")
            self.assertTrue(survey["complete"])
            top_seed = survey["levels"][-1]["positive_face_ids"][0]
            return self.call("geometry-inspect-planar-patch", **region, seed_face_id=top_seed)["datum"]

        point = top_plane("moving")["point_m"]
        plane = top_plane("fixed")
        solve_args = {"moving_entity_id": "moving", "fixed_entity_id": "fixed", "direction_world": [0, 0, 1],
                      "constraints": [{"point_m": point, "plane": plane, "target_offset_m": -.25}],
                      "tolerance_m": 0}
        history = self.call("history_read")
        proposal = self.call(SOLVE, **solve_args)
        self.assertEqual(proposal["solution_status"], "feasible")
        self.assertEqual(proposal["signed_travel_m"], 1.75)
        self.assertEqual(proposal["travel_interval_m"], [1.75, 1.75])
        self.assertEqual(proposal["translation_world_m"], [0, 0, 1.75])
        self.assertEqual(proposal["translate_args"]["base_version"], proposal["world_version"])
        self.assertEqual(proposal["translate_envelope"],
                         {"request_branch": "main", "session_id": self.session.session_id,
                          "expected_revision": self.session.revision})
        self.assertEqual(self.call("history_read"), history)
        self.call("translate", **proposal["translate_args"])
        verification = self.call("geometry-measure-constraint",
                                 first={"kind": "point", "point_m": top_plane("moving")["point_m"]},
                                 first_entity_id="moving", second=top_plane("fixed"), second_entity_id="fixed",
                                 relation="point_plane_offset", target_offset_m=-.25)
        self.assertEqual(verification["signed_offset_m"], -.25)
        self.assertEqual(verification["distance_residual_m"], 0)

        snapshot = {"branch": proposal["branch"], "step": proposal["step"]}
        replay = self.call(SOLVE, **solve_args, **snapshot)
        self.assertEqual(replay["translate_args"], proposal["translate_args"])
        self.assertEqual(self.call(SOLVE, **solve_args)["signed_travel_m"], 0)
        before_stale_write = self.call("state_read")["world"]
        stale = self.session.invoke("translate", replay["translate_args"], expected_revision=self.session.revision)
        self.assertEqual(stale["error_code"], "version_conflict")
        self.assertEqual(self.call("state_read")["world"], before_stale_write)

    def test_world_direction_and_negative_travel_for_sibling_frames(self):
        for entity_id, parent_id, x in (("parent", None, 10), ("moving", "parent", 2), ("fixed", "parent", 6)):
            self.call("geometry-create-assembly", base_version=self.session.world["version"],
                      entity_id=entity_id, parent_id=parent_id, translation_m=[x, 0, 0])
        self.call("geometry-rotate", base_version=self.session.world["version"], ids=["parent"],
                  pivot_m=[10, 0, 0], axis="z", angle_deg=90)
        args = {"moving_entity_id": "moving", "fixed_entity_id": "fixed", "direction_world": [0, -1, 0],
                "constraints": [constraint([1, 0, 0])], "tolerance_m": 0}
        result = self.call(SOLVE, **args, travel_range_m=[-4, -4])
        self.assertEqual(result["solution_status"], "feasible")
        self.assertEqual(result["signed_travel_m"], -4)
        self.assertEqual(result["translation_world_m"], [0, 4, 0])
        self.call("translate", **result["translate_args"])
        entities = {row["id"]: row for row in self.call("state_read")["world"]["entities"]}
        self.assertEqual(entities["moving"]["translation_m"], [6, 0, 0])
        self.assertEqual(entities["fixed"]["translation_m"], [6, 0, 0])

    def test_conflicting_constraints_and_fixed_descendant(self):
        self.call("geometry-create-assembly", entity_id="group", base_version=0)
        self.call("geometry-create-assembly", entity_id="child", parent_id="group", base_version=1)
        args = {"moving_entity_id": "group", "constraints": [constraint([1, 0, 0], 1), constraint([1, 0, 0], 2)],
                "direction_world": [1, 0, 0], "tolerance_m": .01}
        history = self.call("history_read")
        conflict = self.call(SOLVE, **args)
        self.assertEqual(conflict["solution_status"], "infeasible")
        self.assertIsNone(conflict.get("translate_args"))
        for fixed in ("group", "child"):
            with self.subTest(fixed_frame=fixed):
                reply = self.session.invoke(SOLVE, {**args, "fixed_entity_id": fixed})
                self.assertEqual(reply["status"], "failed")
                self.assertEqual(reply["error_code"], "invalid_arguments")
        self.assertEqual(self.call("history_read"), history)

    def test_unresolved_when_entity_pose_cannot_store_the_required_motion(self):
        # Near 1e16, the next representable translation is two metres away.
        for entity_id in ("moving", "fixed"):
            self.call("geometry-create-assembly", entity_id=entity_id, translation_m=[1e16, 0, 0],
                      base_version=self.session.world["version"])
        initial = self.call("state_read")
        result = self.call(SOLVE, moving_entity_id="moving", fixed_entity_id="fixed",
                           constraints=[constraint([1, 0, 0], 1)], direction_world=[1, 0, 0], tolerance_m=0)
        self.assertEqual(result["solution_status"], "unresolved")
        self.assertEqual(result["travel_interval_m"], [1, 1])
        self.assertIsNone(result.get("translate_args"))
        self.assertEqual(self.call("state_read"), initial)


@unittest.skipUnless(find_spec("mcp"), "install the optional MCP SDK to exercise stdio")
class TranslationSolverMCPTests(unittest.TestCase):
    def test_solver_discovery_description_and_unbounded_world_frame_request(self):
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
        async with mcp_client(url) as client:
            search = await client.call_tool("search_tools", {"query": "沿该方向需要移动多少", "limit": 1})
            self.assertFalse(search.isError, search.content)
            self.assertEqual(search.structuredContent["tools"][0]["name"], SOLVE)
            descriptor = await describe_operation(client, SOLVE)
            self.assertTrue(descriptor.annotations.readOnlyHint)
            # At the demo origin, all translations along X keep this anchor on the world Z plane.
            reply = await call_operation(client, SOLVE, {
                "moving_entity_id": "cube-0-0-0", "constraints": [constraint([0, 0, 1])],
                "direction_world": [1, 0, 0], "tolerance_m": 0})
            self.assertFalse(reply.isError, reply.content)
            result = reply.structuredContent["result"]
            self.assertEqual(result["solution_status"], "feasible")
            self.assertEqual(result["travel_interval_m"], [None, None])
            self.assertEqual(result["signed_travel_m"], 0)
