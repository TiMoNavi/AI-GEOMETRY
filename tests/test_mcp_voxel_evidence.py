"""Check which geometry reaches a real stdio client connected to the workbench."""

import asyncio
from importlib.util import find_spec
import json
from threading import Thread
import unittest
from unittest.mock import patch

from angrid.protocol.tool_profiles import INDEXED_SURFACE_TOOLS
from angrid.protocol.tools import AGENT_DIAGNOSTIC_TOOLS
from angrid.transport.server import create_server
from tests.test_mcp import call_operation, describe_operation, mcp_client


@unittest.skipUnless(find_spec("mcp"), "install the optional MCP SDK to exercise stdio")
class VoxelEvidenceTests(unittest.TestCase):
    def test_import_registration_and_cell_bounds_without_source_geometry(self):
        with create_server() as server:
            thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .01})
            thread.start()
            try:
                asyncio.run(self.check_profiles(server))
            finally:
                server.shutdown()
                thread.join()

    async def check_profiles(self, server):
        url = f"http://127.0.0.1:{server.server_port}"

        async def invoke(client, name, args, *, diagnostic=False):
            reply = await call_operation(client, name, args, include_diagnostics=diagnostic)
            self.assertFalse(reply.isError, reply.content)
            self.assertEqual(json.loads(reply.content[0].text), reply.structuredContent)
            return reply.structuredContent

        async with mcp_client(url) as voxel, mcp_client(url, profile="full") as full:
            state = (await invoke(voxel, "history_read", {"limit": 0}))["state"]
            imported = await invoke(voxel, "import_model", {
                "source_path": "GLTF/AI_Geometry_Input.glb", "part_ids": ["A002"],
                "voxel_size_m": .5, "expected_revision": state["revision"],
            })
            asset = imported["result"]
            ref = asset["asset_ref"]
            self.assertEqual(len(asset["source"]["source_to_asset"]), 16)
            self.assertNotIn("bounds_m", asset)
            self.assertNotIn("bounds_m", asset["parts"][0])
            state = (await invoke(voxel, "instantiate_geometry_asset", {
                "asset_ref": ref, "entity_id": "probe", "translation_m": [1, 2, 3],
                "base_version": imported["state"]["world_version"], "expected_revision": imported["state"]["revision"],
            }))["state"]

            raw = (await invoke(full, "list_geometry_parts", {"asset_ref": ref}))["result"]["parts"][0]
            occupied = raw["occupied_representation_bounds_m"]
            self.assertNotEqual(occupied, raw["source_geometry_bounds_m"])
            part = (await invoke(voxel, "list_geometry_parts", {"asset_ref": ref}))["result"]["parts"][0]
            self.assertEqual(part["projection_grids"], raw["projection_grids"])
            self.assertNotIn("source_geometry_bounds_m", part)
            self.assertEqual(part["occupied_representation_bounds_m"], occupied)
            self.assertNotIn("surface_evidence", part)

            snapshot = (await invoke(voxel, "state_read", {}))["result"]
            self.assertEqual(snapshot["world"]["entities"][-1]["translation_m"], [1, 2, 3])
            manifest = snapshot["geometry_assets"][ref]
            self.assertEqual(manifest["voxel_bounds_m"], occupied)
            self.assertEqual(manifest["source"]["source_to_asset"], asset["source"]["source_to_asset"])
            self.assertNotIn("bounds_m", manifest)
            self.assertNotIn("nodes", manifest["parts"][0]["octree"])
            self.assertNotIn("surface_refs", json.dumps(snapshot))
            full_manifest = (await invoke(full, "state_read", {}))["result"]["geometry_assets"][ref]
            self.assertEqual(full_manifest["parts"][0]["bounds_m"], raw["source_geometry_bounds_m"])

            address = {"entity_id": "probe", "part_id": "A002"}
            location = (await invoke(voxel, "geometry-locate-bounds", {
                **address, "compare_to": {"branch": state["branch"], "step": state["head"]},
            }))["result"]
            self.assertTrue(location["comparison_snapshot"]["same_world_pose"])
            self.assertTrue(location["comparison_snapshot"]["same_local_geometry"])
            followup = location["placement_measurement"]
            self.assertEqual(followup["selection"], location["selection"])
            self.assertEqual(followup["basis"], "indexed_surface")
            anchor = (await invoke(voxel, followup["tool"], {
                "axes": {axis: {"selection": followup["selection"], "basis": followup["basis"],
                                "side": "center"} for axis in "xyz"},
                "tolerance_m": .001,
            }))["result"]
            self.assertEqual(anchor["status"], "within_tolerance")
            lo, hi = raw["source_geometry_bounds_m"]["min"], raw["source_geometry_bounds_m"]["max"]
            for observed, a, b, shift in zip(anchor["point_world_m"], lo, hi, [1, 2, 3]):
                self.assertAlmostEqual(observed, (a + b) / 2 + shift)
            for operation in INDEXED_SURFACE_TOOLS:
                definition = await describe_operation(voxel, operation, include_diagnostics=operation in AGENT_DIAGNOSTIC_TOOLS)
                self.assertEqual(definition.inputSchema["properties"]["surface_policy"]["enum"], ["indexed_only"])
            bounds = raw["source_geometry_bounds_m"]
            center = [(low + high) / 2 for low, high in zip(bounds["min"], bounds["max"])]
            section_args = {**address, "coordinate_space": "asset_local", "plane_point_m": center,
                            "plane_normal": [0, 0, 1]}
            with patch.object(server.session._store, "surface_bytes", side_effect=AssertionError("cold source read")):
                footprint = (await invoke(voxel, "geometry-query-projection-containment", {
                    "entity_id": "probe", "part_ids": ["A002"],
                    "container_entity_id": "probe", "container_part_ids": ["A002"]}))["result"]
                self.assertTrue(footprint["contained"])
                self.assertEqual(footprint["outside_area_m2"], 0)
                self.assertEqual(footprint["subject"]["geometry_basis"], "indexed_surface_triangles")
                volume = (await invoke(voxel, "geometry-measure-volume", address))["result"]
                self.assertEqual(volume["geometry_basis"], "indexed_surface_triangles")
                self.assertAlmostEqual(volume["volume_m3"], 2.5 ** 3)
                volume_tool = await describe_operation(voxel, "geometry-measure-volume")
                self.assertIn("plane_normal", volume_tool.inputSchema["properties"])
                self.assertIn("half-space", volume_tool.description)
                halves = (await invoke(voxel, "geometry-measure-volume", {
                    **address, "plane_point_m": center, "plane_normal": [1, 2, 3]}))["result"]
                for name in ("positive_halfspace", "negative_halfspace"):
                    self.assertLessEqual(halves[name]["lower_bound_m3"], 2.5 ** 3 / 2)
                    self.assertGreaterEqual(halves[name]["upper_bound_m3"], 2.5 ** 3 / 2)
                self.assertEqual(halves["geometry_reads"]["indexed_surface_face_reads"], 12)
                section = (await invoke(voxel, "geometry-measure-section", section_args))["result"]
                self.assertAlmostEqual(section["section_area_m2"], 6.25)
                self.assertEqual(section["geometry_reads"]["source_scene_decodes"], 0)
                self.assertEqual(section["geometry_reads"]["indexed_surface_face_reads"], section["candidate_triangle_count"])
                limited = (await invoke(voxel, "geometry-measure-section", {**section_args, "triangle_budget": 1}))["result"]
                self.assertIsNone(limited["section_area_m2"])
                self.assertEqual(limited["stop_reason"], "triangle_budget_reached")
                self.assertEqual(limited["geometry_reads"]["indexed_surface_face_reads"], 1)
                denied = await call_operation(voxel, "geometry-measure-section", {**section_args, "surface_policy": "source_mesh"})
                self.assertTrue(denied.isError)
            observe = (await invoke(voxel, "geometry-observe-cells", address, diagnostic=True))["result"]
            self.assertNotIn("part_bounds_m", observe)
            self.assertIn("bounds_m", observe["cells"][0])
            region = (await invoke(voxel, "resolve_region", {"entity_id": "probe"}, diagnostic=True))["result"]
            self.assertEqual(region["local_bounds_m"], occupied)
            self.assertEqual(region["bounds_basis"], "occupied_asset_envelope")
            focused = await invoke(voxel, "set_region_focus", {
                **address, "branch": state["branch"], "step": state["head"], "expected_revision": state["revision"],
            })
            self.assertEqual(focused["state"]["region_focus"]["bounds_basis"], "octree_cell_extent")
            self.assertEqual(focused["result"]["focus"], focused["state"]["region_focus"])
            self.assertNotIn("surface_refs", json.dumps(focused))

            measurement = await describe_operation(voxel, "geometry-measure-cells")
            self.assertEqual(measurement.inputSchema["properties"]["scan_scope"]["default"], "local")
            with patch.object(server.session._store, "_indexed_node", side_effect=AssertionError("unscoped walk")):
                rejected = await call_operation(voxel, "geometry-measure-cells", {"selection": address, "max_nodes": 65536})
                self.assertTrue(rejected.isError)
                self.assertIn("geometry-locate-bounds", rejected.content[0].text)
                no_purpose = await call_operation(voxel, "geometry-measure-cells",
                                                  {"selection": address, "scan_scope": "whole_support"})
                self.assertTrue(no_purpose.isError)
                self.assertIn("source_message", no_purpose.content[0].text)
                bounds_reply = await invoke(voxel, "geometry-locate-bounds", address)
            evidence_id = bounds_reply["execution_id"]
            self.assertRegex(evidence_id, r"^[1-9][0-9]*$")
            entry, = server.calls.page("default", limit=1, order="asc", row_id=int(evidence_id))["calls"]
            self.assertEqual((entry["tool"], entry["status"]), ("geometry-locate-bounds", "ok"))
            finding = {"id": "probe-location", "title": "Probe location", "summary": "Located its occupied bounds.",
                       "details": {"entity": "probe", "part": "A002"}, "evidence_call_ids": [evidence_id],
                       "expected_revision": focused["state"]["revision"], "call_id": "save-probe"}
            saved = await invoke(voxel, "project-save-finding", finding)
            repeated = await invoke(full, "project-save-finding", finding)
            self.assertNotEqual(saved["execution_id"], repeated["execution_id"])
            self.assertEqual(saved["result"], repeated["result"])
            self.assertEqual(saved["state"]["revision"], repeated["state"]["revision"])
            listed = await invoke(full, "project-list-findings", {})
            self.assertEqual(listed["result"]["findings"], [saved["result"]])
            self.assertEqual(saved["result"]["evidence_call_ids"], [evidence_id])
            other_id = server.documents.create("Separate probe")["id"]
            async with mcp_client(url, other_id) as other:
                self.assertEqual((await invoke(other, "project-list-findings", {}))["result"]["findings"], [])
                self.assertEqual(server.calls.page(other_id, limit=1, order="asc", row_id=int(evidence_id))["calls"], [])
            sliced = (await invoke(voxel, "geometry-measure-cells",
                                   {"selection": address, "measure": "section", "slice_m": center[2]}))["result"]
            self.assertIsNotNone(sliced["section"])
            measured = (await invoke(voxel, "geometry-measure-cells",
                                     {"selection": address, "scan_scope": "whole_support",
                                      "source_message": "Measure support intervals for the complete cube."}))["result"]
            self.assertEqual(measured["geometry_reads"]["source_blob_reads"], 0)
            self.assertIn("support_intervals_m", measured)
            history = await describe_operation(voxel, "history_read")
            self.assertNotIn("include_record", history.inputSchema["properties"])
            with patch.object(server.session._store, "get_geometry_blob",
                              side_effect=AssertionError("source archive reached backend")) as fetch_blob:
                denied = await call_operation(voxel, "history_read", {"include_record": True})
                self.assertTrue(denied.isError)
                fetch_blob.assert_not_called()
            archived = await invoke(full, "history_read", {"include_record": True})
            self.assertTrue(archived["result"]["record"]["geometry_blobs"])

            plate = await invoke(voxel, "geometry-create-plate", {
                "thickness_m": .0625, "expected_revision": saved["state"]["revision"],
            })
            self.assertNotIn("recipe", plate["result"])
            self.assertNotIn("bounds_m", plate["result"])
            batch = await invoke(voxel, "model-instantiate-geometry-assets", {
                "base_version": plate["state"]["world_version"], "expected_revision": plate["state"]["revision"],
                "instances": [{"asset_ref": plate["result"]["asset_ref"], "entity_id": f"native-{i}",
                               "translation_m": [i, 0, 0]} for i in range(3)],
            })
            self.assertEqual(batch["result"]["step"]["change_count"], 3)
            self.assertNotIn("changes", batch["result"]["step"])
            state = batch["state"]
            batch_history = await invoke(voxel, "history_read", {"step": state["head"]})
            self.assertEqual(len(batch_history["result"]["step"]["changes"]), 3)

            edited = await invoke(full, "geometry-edit-plate-hole", {
                "entity_id": "native-1", "width_m": .03125,
                "base_version": state["world_version"], "expected_revision": state["revision"],
            })
            self.assertIn("hole_bounds_m", edited["result"]["step"]["geometry_edit"])
            head = edited["state"]["head"]
            historical = (await invoke(voxel, "history_read", {"step": head, "include_record": False}))["result"]
            changed = (await invoke(voxel, "state_read", {"step": head}))["result"]
            for step in (historical["step"], changed["entry"]):
                self.assertNotIn("geometry_edit", step)
                self.assertNotIn("args", step)
                self.assertEqual(step["tool"], "geometry-edit-plate-hole")
                self.assertEqual(step["change_count"], 1)
            native = next(entity for entity in changed["world"]["entities"] if entity["id"] == "native-1")
            self.assertEqual(native["translation_m"], [1, 0, 0])
            native_manifest = changed["geometry_assets"][native["geometry_ref"]]
            self.assertNotIn("recipe", native_manifest)
            self.assertNotIn("native_geometry", native_manifest["parts"][0])
            self.assertNotIn("bounds_m", native_manifest["parts"][0])

            anchor = (await invoke(voxel, "geometry-locate-cell-anchor", {
                "axes": {axis: {"selection": {"entity_id": "native-0", "part_id": "plate"}, "side": "center"}
                         for axis in "xyz"},
                "tolerance_m": .1,
            }))["result"]
            self.assertEqual(anchor["status"], "within_tolerance")
            self.assertEqual(anchor["geometry_reads"]["source_mesh_faces_loaded"], 0)
            rotated = (await invoke(voxel, "geometry-rotate", {
                "ids": ["native-0"], "axis": "z", "angle_deg": 90, "pivot_m": anchor["point_world_m"],
                "pivot_evidence": anchor["pivot_evidence"], "base_version": edited["state"]["world_version"],
                "expected_revision": edited["state"]["revision"],
            }))["result"]
            self.assertEqual(rotated["step"]["geometry_edit"]["cell_pivot"]["pivot_evidence"], anchor["pivot_evidence"])

            revision = (await invoke(voxel, "history_read", {"limit": 0}))["state"]["revision"]
            ball = (await invoke(voxel, "import_model", {
                "source_path": "GLTF/AI_Geometry_Input.glb", "part_ids": ["A001"],
                "voxel_size_m": .25, "expected_revision": revision}))["result"]
            radial = ball["parts"][0]["radial_bounds"]
            self.assertEqual(radial["coordinate_space"], "asset_local")
            self.assertLess(radial["inner_radius_m"], 1.)
            self.assertGreaterEqual(radial["outer_radius_m"], 1.)
            self.assertLess(radial["outer_radius_m"] - radial["inner_radius_m"], .001)
            for client in (full, voxel):
                part = (await invoke(client, "list_geometry_parts", {
                    "asset_ref": ball["asset_ref"]}))["result"]["parts"][0]
                self.assertEqual(part["radial_bounds"], radial)
            self.assertEqual(rotated["geometry_reads"]["source_blob_reads"], 0)
