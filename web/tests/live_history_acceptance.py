"""Check live replay, generic edit titles and shared project AI polling in an isolated workbench."""

import argparse
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.async_api import async_playwright, expect

from native_geometry_acceptance import workbench
from tests.test_mcp import call_operation, mcp_client


async def verify(url, chrome):
    trace = "live-replay"
    async with async_playwright() as playwright, mcp_client(url, profile="full") as ai:
        created = await call_operation(ai, "generate_stack", {
            "size": 1, "base_version": 0, "expected_revision": 0, "call_id": "one",
            "trace_id": trace, "source_message": "设置测试场景",
        })
        assert not created.isError, created.content
        state = created.structuredContent["state"]
        entity = created.structuredContent["result"]["step"]["hit_ids"][0]
        browser = await playwright.chromium.launch(executable_path=chrome, headless=True,
                    args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        try:
            page = await browser.new_page(viewport={"width": 1440, "height": 900})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            reads = []

            async def session(route):
                reads.append(asyncio.get_running_loop().time())
                await route.fulfill(json={"configured": True, "model": "test", "status": "idle", "events": [],
                    "project_settings": {"import_voxel_size_m": .1, "minimum_cell_size_m": .001},
                    "turns": [{"trace_id": trace, "started_at": 1, "finished_at": 2, "duration_ms": 1000,
                               "status": "completed", "token_usage": None}]})

            await page.route("**/api/documents/default/agent", session)
            await page.route("**/agent/replay?*", lambda route: route.fulfill(json={
                "events": [], "next_after": None, "turns": [{"trace_id": trace, "status": "running"}]}))
            await page.goto(f"{url}/project/default/?trace_id={trace}")
            await expect(page.get_by_label("AI 本轮用量")).to_be_visible()
            await expect(page.get_by_text("发送题目后，这里会显示各个问题的回答状态。")).to_be_visible()
            await page.get_by_role("button", name="连续回放本轮调用").click()
            player = page.get_by_label("操作过程回放", exact=True)
            await expect(player).to_be_visible()
            await player.get_by_role("button", name="暂停过程回放").click()
            original = await player.get_attribute("data-call-id")
            moved = await call_operation(ai, "translate", {
                "base_version": state["world_version"], "expected_revision": state["revision"],
                "call_id": "two", "trace_id": trace, "ids": [entity], "unit": "m", "delta": [2, 0, 0],
                "source_message": "状态二，将底座移动 2 米",
            })
            assert not moved.isError, moved.content
            await player.get_by_text("执行时间线", exact=True).click(timeout=15000)
            await expect(player.locator("li button[data-kind=operation]")).to_have_count(2)
            assert await player.get_attribute("data-call-id") == original
            await expect(page.locator(".history-row strong").last).to_have_text("移动对象 [非八叉树]")
            await expect(page.locator(".history-edit-intent").last).to_have_text("状态二，将底座移动 2 米")
            assert reads and all(b - a > 3.5 for a, b in zip(reads, reads[1:])), reads
            assert not errors, errors
        finally:
            await browser.close()
    print("Chrome preserved the selected call, added the live edit, used the generic title, and shared AI polling.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chrome")
    args = parser.parse_args()
    with TemporaryDirectory() as directory, workbench(Path(directory)) as address:
        asyncio.run(verify(address, args.chrome))
