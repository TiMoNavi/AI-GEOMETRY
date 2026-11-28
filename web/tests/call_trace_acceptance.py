"""Verify that a browser observes calls made through the real stdio MCP adapter.

Run python web/tests/call_trace_acceptance.py [--chrome PATH] from the repository
root. Both the backend database and Vite cache are isolated in a temporary directory.
"""

import argparse
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from playwright.async_api import async_playwright, expect

from native_geometry_acceptance import workbench
from angrid.visualization.render import render_views
from tests.test_mcp import call_operation, mcp_client


async def verify(url, chrome):
    async with async_playwright() as playwright, mcp_client(url, profile="full") as ai:
        browser = await playwright.chromium.launch(
            executable_path=chrome, headless=True,
            args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"],
        )
        try:
            page = await browser.new_page(viewport={"width": 1500, "height": 980})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            await page.goto(f"{url.rstrip('/')}/project/default/")
            await page.get_by_role("tab", name="调用记录", exact=True).click()
            position = page.locator(".step-count")
            undo = page.get_by_role("button", name="撤销", exact=True)
            redo = page.get_by_role("button", name="重做", exact=True)
            log = page.get_by_label("执行日志", exact=True)
            detail = page.get_by_label("执行详情", exact=True)

            def row(tool, status="ok", source="mcp"):
                return log.locator(f'button[data-tool="{tool}"][data-status="{status}"][data-source="{source}"]')

            await expect(position).to_have_text("步骤 0 / 0")
            await expect(undo).to_be_disabled()
            await expect(redo).to_be_disabled()
            chain = "mcp-geometry-inspection"
            generated = await call_operation(ai, "generate_stack", {
                "size": 1, "base_version": 0, "expected_revision": 0, "call_id": "create-one",
                "trace_id": chain, "source_message": "生成一个方块并查看边界",
            })
            assert not generated.isError, generated.content
            entity = generated.structuredContent["result"]["step"]["hit_ids"][0]
            await expect(position).to_have_text("步骤 1 / 1")
            await expect(page.locator(".history-row strong")).to_have_text("生成方块堆 [非八叉树]")
            await expect(page.locator(".tool-list code")).to_have_text("generate_stack [非八叉树]")
            await expect(undo).to_be_enabled()
            await expect(redo).to_be_disabled()
            await row("generate_stack").click()
            await expect(detail).to_contain_text("生成一个方块并查看边界")
            await detail.get_by_text("输入参数", exact=True).click()
            await expect(detail.locator("pre").first).to_contain_text('"size": 1')

            # A real deferred calculation blocks here until the browser sees its live stages.
            started, release = Event(), Event()

            def render_during_inspection(*args, **kwargs):
                started.set()
                if not release.wait(20):
                    raise TimeoutError("Browser did not observe the running render")
                return render_views(*args, **kwargs)

            with patch("angrid.visualization.render.render_views", render_during_inspection):
                capture = asyncio.create_task(call_operation(ai, "capture_view", {
                    "views": ["front"], "width": 64, "height": 64, "trace_id": chain,
                }))
                try:
                    assert await asyncio.to_thread(started.wait, 10), "Capture did not reach the renderer"
                    await row("capture_view", "running").click(timeout=12000)
                    await expect(detail.locator('[data-stage="compute"]')).to_be_visible()
                finally:
                    release.set()
                    captured = await capture
                assert not captured.isError, captured.content
            await expect(row("capture_view")).to_be_visible()
            await expect(detail.locator('[data-stage="reply"]')).to_be_visible()

            queried = await call_operation(ai, "query_entity_bounds", {"entity_id": entity, "trace_id": chain})
            assert not queried.isError, queried.content
            failed = await call_operation(ai, "query_entity_bounds", {"entity_id": "missing-entity", "trace_id": chain})
            assert failed.isError, failed.content
            await row("query_entity_bounds", "failed").click()
            await expect(detail).to_contain_text("missing-entity")
            await expect(detail).to_contain_text(failed.structuredContent["error"])
            await expect(position).to_have_text("步骤 1 / 1")

            for button, tool, head in ((undo, "history_undo", 0), (redo, "history_redo", 1)):
                async with page.expect_response(lambda r: r.url.endswith("/tools/call") and
                                                r.request.post_data_json.get("tool") == tool) as pending:
                    await button.click()
                reply = await (await pending.value).json()
                assert reply["status"] == "ok" and reply["state"]["head"] == head, reply
                await expect(position).to_have_text(f"步骤 {head} / 1")
                await expect(undo if head else redo).to_be_enabled()
                await expect(redo if head else undo).to_be_disabled()
                await row(tool, source="browser").click()
                await expect(detail.locator('[data-stage="dispatch"]')).to_be_visible()
                await expect(detail.locator(".log-positions button")).to_have_text([
                    f"main · 第 {1 - head} 步", f"main · 第 {head} 步",
                ])

            await detail.get_by_role("button", name="main · 第 0 步").click()
            await expect(position).to_have_text("步骤 0 / 1")
            await expect(page.locator(".headline-stats b").first).to_have_text("0")
            await page.get_by_role("button", name="返回当前步骤", exact=True).click()
            await expect(position).to_have_text("步骤 1 / 1")

            # MCP sees exactly the cursor last moved by the browser.
            state = (await call_operation(ai, "state_read", {})).structuredContent["state"]
            assert (state["branch"], state["head"], state["tip"]) == ("main", 1, 1)
            await row("query_entity_bounds").click()
            await detail.get_by_text("结果摘要", exact=True).click()
            await expect(detail.locator("pre").last).to_contain_text(entity)
            await log.get_by_role("button", name="查看同一链路").click()
            tools = log.locator("button[data-tool]")

            async def check_chain(names):
                await expect(tools).to_have_count(len(names))
                for index, name in enumerate(names):
                    await expect(tools.nth(index)).to_have_attribute("data-tool", name)

            await check_chain(["generate_stack", "capture_view", "query_entity_bounds", "query_entity_bounds"])
            await expect(tools.locator(".execution-name")).to_have_text(
                ["generate_stack [非八叉树]", "capture_view", "读取实体范围", "读取实体范围"])
            await expect(row("query_entity_bounds", "failed")).to_be_visible()
            await expect(row("history_undo", source="browser")).to_have_count(0)
            await log.get_by_role("button", name="全部调用").click()

            await page.get_by_role("tab", name="工具调用", exact=True).click()
            resume = page.get_by_role("button", name="返回执行位置进行编辑", exact=True)
            if await resume.is_visible():
                await resume.click()
            panel = page.locator("details.native-tools")
            if await panel.get_attribute("open") is None:
                await panel.locator("summary").click()
            menu = panel.get_by_role("combobox", name="操作", exact=True)
            await expect(menu.locator('option[value="geometry-create-assembly"]')).to_have_text("创建装配 [非八叉树]")
            await expect(menu.locator('option[value="geometry-split-part"]')).to_have_text("用平面拆分部件")
            await menu.select_option("geometry-create-plate")
            await panel.get_by_label("新实体 ID").fill("trace-plate")
            await panel.get_by_role("button", name="生成平板", exact=True).click()
            await expect(position).to_have_text("步骤 2 / 2")
            await row("instantiate_geometry_asset", source="browser").click()
            await log.get_by_role("button", name="查看同一链路").click()
            await check_chain(["geometry-create-plate", "instantiate_geometry_asset"])
            await expect(row("geometry-create-plate", source="browser")).to_be_visible()
            await expect(row("instantiate_geometry_asset", source="browser")).to_be_visible()
            await log.get_by_role("button", name="全部调用").click()
            measured = await call_operation(ai, "geometry-measure-projection-distance", {
                "entity_id": "trace-plate", "gate_segment_m": [[-1, 0], [-1, 1]], "threshold_m": 1,
            })
            assert not measured.isError, measured.content
            await row("geometry-measure-projection-distance").click()
            await expect(detail.locator(".execution-name")).to_have_text("测量投影距离")
            await expect(detail).to_contain_text("本次计算方式")
            await expect(detail).to_contain_text("直接计算")

            measurements = [
                ("geometry-measure-volume", {"entity_id": "trace-plate"}, "volume_m3", "m³"),
                ("geometry-measure-projection", {"entity_id": "trace-plate"}, "projected_area_m2", "m²"),
                ("geometry-measure-section", {"entity_id": "trace-plate", "part_id": "plate",
                 "coordinate_space": "asset_local", "plane_point_m": [0, 0, .0078125],
                 "plane_normal": [0, 0, 1]}, "section_area_m2", "m²"),
            ]
            for tool, arguments, field, unit in measurements:
                response = await call_operation(ai, tool, {**arguments, "trace_id": "geometry-measurements"})
                assert not response.isError, response.content
                value = response.structuredContent["result"][field]
                assert value > 0, (field, value)
                await row(tool).click()
                results = detail.get_by_label("几何结果")
                await expect(results).to_contain_text(f"{value} {unit}")
                await expect(results).to_contain_text("几何依据")
            contact = await call_operation(ai, "query_entity_relation", {
                "entity_a_id": entity, "entity_b_id": "trace-plate",
                "query_options": {"source_policy": "source_topology"}, "trace_id": "geometry-measurements",
            })
            assert not contact.isError, contact.content
            await row("query_entity_relation").click()
            await expect(detail.get_by_label("几何结果")).to_contain_text("实体关系")
            await expect(detail.get_by_label("几何结果")).to_contain_text("边界交集")
            await detail.get_by_role("button", name="查看同一链路").click()
            await expect(log.locator("button[data-tool]")).to_have_count(4)

            await page.reload()
            await page.get_by_role("tab", name="调用记录", exact=True).click()
            await expect(position).to_have_text("步骤 2 / 2")
            await expect(log.locator("button[data-tool]")).to_have_count(4)
            await log.get_by_role("button", name="全部调用").click()
            await expect(row("history_redo", source="browser")).to_be_visible()
            await page.set_viewport_size({"width": 390, "height": 844})
            if not await page.locator(".sidebar.calls.open").is_visible():
                await page.get_by_role("button", name="打开调用记录").click()
            await row("query_entity_bounds", "failed").click()
            await expect(detail).to_contain_text("missing-entity")

            historic = await call_operation(ai, "geometry-measure-volume", {
                "entity_id": entity, "branch": "main", "step": 1, "trace_id": "historical-volume"})
            assert not historic.isError, historic.content
            calls = await (await page.request.get(url + "/api/calls?trace_id=historical-volume")).json()
            call_id = calls["calls"][0]["id"]
            await log.locator(f'button[data-call-key="{call_id}"]').click()
            await expect(detail).to_contain_text("historical-volume")
            permalink = await detail.get_by_role("link", name="的链接").get_attribute("href")
            assert permalink.startswith("/project/default/?call="), permalink
            for _ in range(21):
                await call_operation(ai, "state_read", {})
            latest = await (await page.request.get(url + "/api/calls?limit=20")).json()
            assert int(permalink.split("=")[-1]) not in [call["id"] for call in latest["calls"]]
            for width in (1500, 390):
                await page.set_viewport_size({"width": width, "height": 900})
                await page.goto(url + permalink)
                await expect(detail.get_by_label("几何结果")).to_be_visible()
                await expect(detail).to_contain_text(f'{historic.structuredContent["result"]["volume_m3"]} m³')
                await expect(position).to_have_text("步骤 1 / 2")
            state = (await call_operation(ai, "state_read", {})).structuredContent["state"]
            assert (state["branch"], state["head"]) == ("main", 2)
            observed = await call_operation(ai, "geometry-observe-cells", {
                "entity_id": "trace-plate", "part_id": "plate", "levels": 4, "max_nodes": 1024}, include_diagnostics=True)
            leaf = next(c for c in observed.structuredContent["result"]["cells"] if c["state"] == "boundary")
            face = await call_operation(ai, "geometry-read-cell-surface", {
                "entity_id": "trace-plate", "part_id": "plate", "branch": "main", "step": 2,
                "depth": leaf["depth"], "morton": leaf["morton"], "trace_id": "linked-leaf"}, include_diagnostics=True)
            assert not face.isError, face.content
            leaf_calls = await (await page.request.get(url + "/api/calls?trace_id=linked-leaf")).json()
            await page.goto(f"{url}/project/default/?call={leaf_calls['calls'][0]['id']}")
            leaf_button = detail.get_by_role("button", name="查看格内曲面")
            await expect(leaf_button).to_be_visible()
            async with page.expect_response(lambda r: r.url.endswith("/tools/call") and
                                            r.request.post_data_json.get("tool") == "geometry-read-cell-surface") as fetched:
                await leaf_button.click()
            replay = await (await fetched.value).json()
            assert replay["result"]["address"] == face.structuredContent["result"]["address"]
            assert replay["result"]["step"] == 2
            project = await page.request.post(url + "/api/documents", data={"name": "独立查看"})
            second = (await project.json())["document"]["id"]
            await page.goto(url + permalink.replace("/default/", f"/{second}/"))
            await expect(position).to_have_text("步骤 0 / 0")
            await expect(log.get_by_role("alert")).to_contain_text("当前工作区的此工程没有调用记录")
            await log.get_by_role("button", name="全部调用").click()
            await expect(log.get_by_text("暂无工具执行记录。")).to_be_visible()
            await expect(log.locator("button[data-tool]")).to_have_count(0)
            assert not errors, errors
            print("Real MCP and browser calls shared one cursor. Chrome saw a running render, its result, "
                  "failed reads, browser undo/redo, a four-call trace, refresh and project isolation.")
        finally:
            await browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chrome")
    options = parser.parse_args()
    with TemporaryDirectory() as directory, workbench(Path(directory)) as address:
        asyncio.run(verify(address, options.chrome))
