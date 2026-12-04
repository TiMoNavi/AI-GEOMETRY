"""Check that ordinary task language finds observations and motion queries."""

import asyncio
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from angrid.protocol.tool_discovery import search_tools
from angrid.protocol.tools import tool_definitions


class IntentDiscoveryTests(unittest.TestCase):
    def test_voxel_catalog_exposes_indexed_mesh_measurements(self):
        from angrid.protocol.tool_profiles import VOXEL_TOOLS

        voxel = [definition for definition in tool_definitions() if definition["name"] in VOXEL_TOOLS]
        for query, expected in (("计算封闭球的网格体积", "geometry-measure-volume"),
                                ("椅子到墙面的最短表面距离", "geometry-measure-cell-clearance"),
                                ("竖直下降全程穿入和终点承托", "motion-check-translation"),
                                ("原位移动顶面并保持其余面", "geometry-offset-planar-patch")):
            with self.subTest(query=query):
                self.assertEqual(search_tools(voxel, query)[0]["name"], expected)

    @classmethod
    def setUpClass(cls):
        cls.catalog = tool_definitions()

    def candidates(self, query):
        results = search_tools(self.catalog, query)
        self.assertLessEqual(len(results), 6)
        return [item["name"] for item in results]

    def test_voxel_intents_surface_composed_queries(self):
        for query, expected in (("体素投影面积", "geometry-measure-cells"),
                                ("批量摆放已定位的资产", "model-instantiate-geometry-assets"),
                                ("根据地板前左角定位旋转中心", "geometry-locate-cell-anchor"),
                                ("体素居中", "geometry-align-cells"),
                                ("voxel connectivity", "geometry-group-cells"),
                                ("体素拉伸", "geometry-extrude-cells"),
                                ("体素反查截面积对应的高度", "geometry-find-cell-sections"),
                                ("find voxel sections by target area", "geometry-find-cell-sections"),
                                ("体素占地是否越界", "geometry-compare-cell-footprints"),
                                ("compare voxel footprints", "geometry-compare-cell-footprints"),
                                ("体素占地边缘到线段的距离", "geometry-measure-cell-footprint-distance"),
                                ("体素定位销与孔配合", "geometry-match-cell-features"),
                                ("体素盲孔还是贯通", "geometry-check-cell-passage"),
                                ("体素跨层追踪分量", "geometry-track-cell-layers"),
                                ("三维材料交差和接触维数", "geometry-compare-cell-material"),
                                ("体素拟合平面", "geometry-fit-cell-datum"),
                                ("体素基准夹角", "geometry-measure-cell-datum-angle"),
                                ("体素按斜平面裁切", "geometry-clip-cells")):
            with self.subTest(query=query):
                self.assertEqual(self.candidates(query)[0], expected)

    def test_door_motion_depends_on_requested_relationship(self):
        cases = {
            "这把椅子会挡住开门吗": "motion-check-cell-rotation",
            "门能从闭合位开到九十度吗": "motion-check-cell-rotation",
            "Does this door swing clear?": "motion-check-cell-rotation",
            "Can this door open?": "motion-check-cell-rotation",
            "门能不能打开": "motion-check-cell-rotation",
            "开门时会不会被椅子挡住": "motion-check-cell-rotation",
            "使用源网格检查开门是否受阻": "motion-check-rotation",
            "开门扫掠停滞，请 Jev 选择补证方式": "motion-check-rotation",
            "Jev followup for a stalled door swing": "motion-check-rotation",
            "用 Jev 为这次旋转碰撞选下一步": "motion-check-rotation",
            "Jev 给开门附近的候选格排序": "geometry-prioritize-cell-regions",
            "Is the sliding door blocked?": "motion-check-cell-translation",
            "推拉门能不能打开": "motion-check-cell-translation",
            "推拉门中途会不会卡住": "motion-check-cell-translation",
            "家具占地边缘到门洞底边的距离": "geometry-measure-cell-opening-distance",
            "完整占地是否越出地板": "geometry-query-projection-containment",
            "footprint containment": "geometry-query-projection-containment",
            "占地投影到门洞给定端点线段的距离": "geometry-measure-cell-footprint-distance",
            "the distance from this chair to a wall": "geometry-measure-cell-clearance",
            "distance to the wall opening": "geometry-measure-cell-opening-distance",
            "源网格家具占地边缘到门洞底边的距离": "geometry-measure-projection-distance",
            "到打开的门洞底边的投影距离": "geometry-measure-cell-opening-distance",
            "distance from the footprint to an open doorway": "geometry-measure-cell-opening-distance",
            "measure the distance to the doorway": "geometry-measure-cell-opening-distance",
        }
        for query, expected in cases.items():
            with self.subTest(query=query):
                self.assertEqual(self.candidates(query)[0], expected)

    def test_support_face_contact_prefers_projected_support_evidence(self):
        for query in ("椅子支撑面与地面是否面接触", "chair foot support contact with floor"):
            with self.subTest(query=query):
                self.assertEqual(self.candidates(query)[0], "geometry-measure-cell-support-contact")

    def test_anonymous_shape_requests_find_spatial_evidence(self):
        for query in ("窗户和画框怎么区分", "这面墙是窗户还是画", "distinguish a window from a picture frame", "is this wall a window or a picture"):
            with self.subTest(query=query):
                candidates = self.candidates(query)
                self.assertIn("geometry-measure-section", candidates)
                self.assertNotIn("analyze_geometry_components", candidates)
                self.assertNotIn("geometry-observe-cells", candidates)

    def test_diagnostic_operations_require_explicit_discovery(self):
        ordinary = self.candidates("geometry-observe-cells")
        diagnostic = search_tools(self.catalog, "geometry-observe-cells", include_diagnostics=True)

        self.assertNotIn("geometry-observe-cells", ordinary)
        self.assertEqual(diagnostic[0]["name"], "geometry-observe-cells")
        self.assertEqual(diagnostic[0]["agent_visibility"], "diagnostic")

    @unittest.skipUnless(find_spec("mcp"), "requires the optional MCP SDK")
    def test_task_brief_spatial_suboperation_lookup_obeys_the_connected_profile(self):
        from tests.test_documents import serve
        from tests.test_mcp import mcp_client

        async def check(url):
            for profile in ("voxel", "full"):
                async with mcp_client(url, profile=profile, task_brief=True) as client:
                    for diag in (False, True):
                        for query, voxel_support in (
                            ("geometry-query-spatial", True), ("material-vdb", True), ("HDDA", True),
                            ("select-brick", True), ("线段材料区间", True), ("signed-distance", False),
                            ("有符号距离场", False), ("对偶轮廓重建", False), ("rank-points", False),
                        ):
                            with self.subTest(profile=profile, diag=diag, query=query):
                                reply = await client.call_tool("search_tools", {
                                    "query": query, "include_diagnostics": diag})
                                names = [item["name"] for item in reply.structuredContent["tools"]]
                                expected = diag and (voxel_support or profile == "full")
                                self.assertEqual(names, ["geometry-query-spatial"] if expected else [])
                                if expected:
                                    signature = reply.structuredContent["tools"][0]["call_signature"]
                                    self.assertEqual(set(signature["required"]), {"asset_ref", "part_id", "operations"})
                                    ops = signature["operations_by_op"]
                                    if query == "geometry-query-spatial":
                                        self.assertEqual("signed-distance" in ops, profile == "full")
                                        self.assertEqual(ops["trace-segment"], ["start", "end"])
                                    elif query == "HDDA":
                                        self.assertEqual(set(ops), {"trace-segment"})
                                        self.assertEqual(ops["trace-segment"]["required"]["start"]["minItems"], 3)

        with TemporaryDirectory() as directory, serve(Path(directory) / "project.db") as server:
            asyncio.run(check(f"http://127.0.0.1:{server.server_port}"))

    def test_task_brief_compact_signatures_respect_complex_schemas_and_write_envelopes(self):
        def exact(query):
            return search_tools(self.catalog, query, literal_only=True)[0]

        signature = exact("project-save-finding")["call_signature"]
        self.assertEqual(set(signature["required"]), {"id", "title", "summary"})
        self.assertEqual(signature["required_envelope"], ["expected_revision"])
        self.assertIn("evidence_call_ids", signature["optional"])
        self.assertNotIn("call_signature", exact("geometry-select-cells"))  # Alternative inputs use describe_tool.
        self.assertNotIn("call_signature", exact("projection"))  # Fuzzy search stays compact.
        self.assertNotIn("call_signature", search_tools(self.catalog, "project-save-finding")[0])
        incomplete = {"name": "geometry-query-spatial", "inputSchema": {"properties": {}}}
        result, = search_tools([incomplete], incomplete["name"], include_diagnostics=True, literal_only=True)
        self.assertNotIn("call_signature", result)

    def test_exact_missing_tool_in_older_catalog_does_not_substitute_a_neighbor(self):
        old_names = {"geometry-read-cell-surface", "geometry-measure-section"}
        old = [{k: v for k, v in d.items() if k != "agent_visibility"} for d in self.catalog if d["name"] in old_names]
        for missing in ("geometry-compare-cell-material", "geometry-track-cell-layers"):
            self.assertEqual(search_tools(old, missing), [])
            self.assertEqual(search_tools(old, missing, include_diagnostics=True), [])
        name = "geometry-read-cell-surface"
        self.assertEqual(search_tools(old, name), [])
        found, = search_tools(old, name, include_diagnostics=True)
        self.assertEqual((found["name"], found["agent_visibility"]), (name, "diagnostic"))
        self.assertEqual(search_tools(old, "geometry-measure")[0]["name"], "geometry-measure-section")
        self.assertEqual(search_tools(old, "测量截面")[0]["name"], "geometry-measure-section")

    def test_ordinary_geometry_queries_find_the_requested_predicate(self):
        for query, expected in (
            ("两个零件是否有接触或穿入", "geometry-compare-cell-material"),
            ("房间里的物体是否穿墙", "geometry-compare-cell-material"),
            ("两件物体是否干涉", "geometry-compare-cell-material"),
            ("检查两个物体有没有重叠，不使用源面", "geometry-compare-cell-material"),
            ("do these solids overlap", "geometry-compare-cell-material"),
            ("求椅子在地板上的投影面积", "geometry-measure-cells"),
            ("measure projected area", "geometry-measure-cells"),
            ("两个部件的占地投影有重叠吗", "geometry-compare-cell-footprints"),
            ("从粗到细识别支撑腿", "geometry-select-cells"),
            ("粗观察后用 Jev 做候选格排序", "geometry-prioritize-cell-regions"),
            ("读取局部字符切片", "geometry-select-cells"),
            ("观察局部结构", "geometry-select-cells"),
            ("找出不同高度上的局部部件", "geometry-track-cell-layers"),
            ("identify structural parts at different heights", "geometry-track-cell-layers"),
            ("比较两个零件的间距", "geometry-measure-cell-clearance"),
            ("只用体素，不读取源网格，求两个实物的间距", "geometry-measure-cell-clearance"),
            ("how far apart are these parts", "geometry-measure-cell-clearance"),
        ):
            with self.subTest(query=query):
                self.assertEqual(self.candidates(query)[0], expected)

    def test_surface_plane_motion_and_export_preserve_their_geometry(self):
        for query, expected in (
            ("求门扇与椅子的最近三维表面距离", "query_entity_relation"),
            ("shortest surface distance between door and frame", "query_entity_relation"),
            ("使用源网格检查实体是否重叠", "query_entity_relation"),
            ("源网格投影面积", "geometry-measure-projection"),
            ("求物体投影的轮廓顶点", "geometry-measure-projection"),
            ("求投影到斜面的面积", "geometry-measure-projection"),
            ("project onto an oblique plane", "geometry-measure-projection"),
            ("测量任意平面上的截面", "geometry-measure-section"),
            ("沿直线运动时是否干涉", "motion-check-cell-translation"),
            ("导出修改后的网格", "model-export-geometry"),
            ("导出体素网格", "model-export-geometry"),
        ):
            with self.subTest(query=query):
                self.assertEqual(self.candidates(query)[0], expected)

    def test_interface_search_registration_and_travel(self):
        for query in ("哪里有互补的接口", "find complementary interfaces", "火箭发射台怎么对接", "how do I dock the rocket to the launch pad"):
            with self.subTest(query=query):
                candidates = self.candidates(query)
                self.assertIn("geometry-analyze-recesses", candidates)
                self.assertIn("geometry-measure-section", candidates)
        for query in ("两组对应点怎么配准", "align two unordered point sets"):
            with self.subTest(query=query):
                self.assertEqual(self.candidates(query)[0], "geometry-match-planar-landmarks")
        for query in ("插入时中途会碰到吗", "slide into the socket without collision"):
            with self.subTest(query=query):
                self.assertEqual(self.candidates(query)[0], "motion-check-cell-translation")
