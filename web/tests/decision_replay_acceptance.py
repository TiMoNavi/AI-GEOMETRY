"""Check recorded candidate selection in both replay entry points against a temporary project."""

import argparse
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.async_api import async_playwright, expect

from native_geometry_acceptance import workbench
from recursive_trace_acceptance import operation
from tests.test_mcp import mcp_client


async def verify(url, chrome):
    async with mcp_client(url, document="default") as client, async_playwright() as playwright:
        asset = await operation(client, "geometry-create-plate", "准备一个可定位的实体块",
                                expected_revision=0, call_id="create", width_m=1., depth_m=1.,
                                thickness_m=1., voxel_size_m=.125)
        placed = await operation(client, "instantiate_geometry_asset", "将实体块放在世界坐标 2、3、4",
                                 asset_ref=asset["result"]["asset_ref"], entity_id="block", base_version=0,
                                 translation_m=[2., 3., 4.], expected_revision=asset["state"]["revision"],
                                 call_id="place")
        goal = "寻找具有支撑面的两个候选区域"
        trace = "decision-replay"
        selection = {"entity_id": "block", "part_id": "plate"}
        reply = await operation(client, "geometry-prioritize-cell-regions", "记录本地选区",
                                selection=selection, goal=goal, strategy="local", region_budget=2,
                                candidate_depth=1, observation_levels=2, trace_id=trace, branch="main", step=1)
        call_id = reply["execution_id"]
        browser = await playwright.chromium.launch(executable_path=chrome, headless=True,
            args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        try:
            page = await browser.new_page(viewport={"width": 1440, "height": 960})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            response = await page.request.get(f"{url}/api/documents/default/calls", params={"id": call_id})
            receipt = (await response.json())["calls"][0]["visualization"]
            decision = receipt["decision"]
            selected = decision["selected_ids"]
            assert decision["candidate_count"] == 8 and len(selected) == 2 and decision["strategy_used"] == "local"
            by_id = {option["id"]: option for option in decision["candidates"]}
            other = next(option for option in by_id if option not in selected)
            canvas = page.locator(".center canvas")
            await page.goto(f"{url}/project/default/?call={call_id}")

            async def check(container):
                panel = container.get_by_label("区域选择", exact=True)
                await expect(panel.locator("summary")).to_contain_text("、".join(selected))
                await expect(canvas).to_have_attribute("data-review-boxes", "2")
                await panel.locator("summary").click()
                await expect(panel).to_contain_text(goal)
                for index, candidate_id in enumerate([other, selected[0]]):
                    recorded = by_id[candidate_id]
                    target = recorded["target"]
                    assert target["world_pose"]["translation"] == [2., 3., 4.]
                    await panel.get_by_label("检查候选区域").select_option(candidate_id)
                    await expect(canvas).to_have_attribute("data-review-cell", f"{target['depth']}:{target['morton']}")
                    await expect(page.get_by_label("当前计算对象")).to_contain_text(
                        ("已入选 " if index else "查看候选 ") + candidate_id)
                    for view in ("xy", "xz", "yz"):
                        grid = panel.get_by_label("候选区域投影").locator("figure").filter(has_text=view.upper())
                        await expect(grid.locator(".decision-grid-row")).to_have_text(recorded["projections"][view])
                await panel.locator("summary").click()
                await expect(canvas).to_have_attribute("data-review-boxes", "2")
                await container.get_by_role("button", name="查看选择前的计算过程").click()
                events = container.get_by_label("递归事件回放")
                await expect(events).to_have_attribute("data-event-index", "0")
                await expect(panel).to_have_count(0)
                await container.get_by_role("button", name="返回选择结果").click()
                await expect(panel).to_have_count(1)
                await expect(canvas).to_have_attribute("data-review-boxes", "2")

            await check(page.get_by_label("执行详情"))
            await page.goto(f"{url}/project/default/?trace_id={trace}")
            await page.get_by_role("button", name="连续回放本轮调用").click()
            player = page.get_by_label("操作过程回放", exact=True)
            await check(player)
            await expect(player.get_by_role("button", name="继续过程回放")).to_be_visible()
            state = (await operation(client, "state_read", "核对回放后的编辑位置"))["state"]
            assert (state["head"], state["revision"]) == (1, placed["state"]["revision"])
            assert not errors, errors
            print("Chrome verified both replay entries, 8 candidates, two selected regions, "
                  "candidate Morton addresses and all three projection grids. Edit cursor stayed at main/1.")
        finally:
            await browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chrome")
    args = parser.parse_args()
    with TemporaryDirectory() as directory, workbench(Path(directory)) as address:
        asyncio.run(verify(address, args.chrome))
