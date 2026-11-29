"""Replay persisted cell traversal events in Chromium against an isolated workbench."""

import argparse
import asyncio
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from playwright.async_api import async_playwright, expect

from native_geometry_acceptance import workbench
from tests.test_mcp import call_operation, mcp_client


async def operation(client, name, note, **arguments):
    reply = await call_operation(client, name, {**arguments, "source_message": note})
    assert not reply.isError, (name, reply.content)
    return reply.structuredContent


async def event_pages(page, api, row):
    events = []
    offset = 0
    while offset is not None:
        response = await page.request.get(f"{api}/{row['id']}/events", params={"offset": offset, "limit": 13})
        assert response.ok, await response.text()
        chunk = await response.json()
        assert chunk["offset"] == len(events)
        events.extend(chunk["events"])
        offset = chunk["next_offset"]
        assert offset is None or offset == len(events) and chunk["events"]
    expected = row["visualization"].get("operation_trace", {}).get("event_count", row.get("progress_event_count"))
    assert len(events) == chunk["total"] == expected
    return events


async def seek_event(controls, index):
    slider = controls.get_by_role("slider", name=re.compile("事件序号$"))
    await expect(slider).to_have_count(1)
    await slider.evaluate("""(element, value) => {
        const setValue = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
        setValue.call(element, String(value));
        element.dispatchEvent(new Event("input", {bubbles: true}));
    }""", index + 1)


async def verify(url, chrome):
    async with mcp_client(url, document="default") as client, async_playwright() as playwright:
        state = (await operation(client, "state_read", "读取临时工程的初始版本"))["state"]
        asset = await operation(client, "geometry-create-plate", "生成供递归观察的板件",
                                expected_revision=state["revision"], call_id="create-plate",
                                width_m=.125, depth_m=.125, thickness_m=.03125, voxel_size_m=.015625)
        placed = await operation(client, "instantiate_geometry_asset", "在原点放置板件",
                                 asset_ref=asset["result"]["asset_ref"], entity_id="plate", base_version=0,
                                 translation_m=[0, 0, 0],
                                 expected_revision=asset["state"]["revision"], call_id="place-plate")
        trace = "recursive-cell-browser-acceptance"
        lookup = await operation(client, "geometry-select-cells", "读取第一步板件的递归格事件",
                                 selection={"entity_id": "plate", "part_id": "plate"}, depth=3, max_nodes=256,
                                 branch="main", step=1, trace_id=trace)
        assert lookup["result"]["step"] == 1
        measured = await operation(client, "geometry-measure-cells", "逐格累加旧快照板件的材料体积",
                                   selection={"entity_id": "plate", "part_id": "plate"},
                                   branch="main", step=1, trace_id=trace, scan_scope="whole_volume")
        passage_runs = []
        for label, nodes, regions in (("through", 4096, None), ("unresolved", 1, None),
                                      ("blocked", 4096, [{"depth": 1, "morton": 0}, {"depth": 1, "morton": 7}])):
            selection = {"entity_id": "plate", "part_id": "plate"}
            if regions is not None:
                selection["regions"] = regions
            response = await operation(client, "geometry-check-cell-passage", "检查两个局部轴端面之间的空域",
                                       selection=selection, region={"depth": 0, "morton": 0}, axis="x",
                                       branch="main", step=1, max_nodes=nodes, trace_id=trace)
            result = response["result"]
            assert result["status"] == label, result
            passage_runs.append(result)
        clearance_asset = await operation(client, "geometry-create-plate", "生成用于材料距离演示的实体块",
                                          expected_revision=placed["state"]["revision"], call_id="create-clearance-block",
                                          width_m=.125, depth_m=.125, thickness_m=.125, voxel_size_m=.015625)
        moving_block = await operation(client, "instantiate_geometry_asset", "放置距离计算的移动实体",
                                       asset_ref=clearance_asset["result"]["asset_ref"],
                                       entity_id="clearance-moving", base_version=1,
                                       translation_m=[0, 0, 0],
                                       expected_revision=clearance_asset["state"]["revision"],
                                       call_id="place-clearance-moving")
        fixed_block = await operation(client, "instantiate_geometry_asset", "放置距离计算的固定实体",
                                      asset_ref=clearance_asset["result"]["asset_ref"],
                                      entity_id="clearance-fixed", base_version=2,
                                      translation_m=[.25, 0, 0],
                                      expected_revision=moving_block["state"]["revision"],
                                      call_id="place-clearance-fixed")
        clearance = await operation(client, "geometry-measure-cell-clearance", "测量两块板件之间的材料距离",
                                    moving={"entity_id": "clearance-moving", "part_id": "plate"},
                                    fixed={"entity_id": "clearance-fixed", "part_id": "plate"},
                                    branch="main", step=3, trace_id=trace)
        moved = await operation(client, "translate", "移动板件以核对旧快照回放",
                                ids=["plate"], delta=[.25, 0, 0], unit="m", base_version=3,
                                call_id="move-plate", expected_revision=fixed_block["state"]["revision"])
        browser = await playwright.chromium.launch(executable_path=chrome, headless=True,
            args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        try:
            page = await browser.new_page(viewport={"width": 1500, "height": 980})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            api = f"{url}/api/documents/default/calls"
            query = await page.request.get(api, params={"trace_id": trace})
            assert query.ok, await query.text()
            recorded_calls = (await query.json())["calls"]
            calls = {row["tool"]: row for row in recorded_calls}
            passage_calls = sorted((r for r in recorded_calls if r["tool"] == "geometry-check-cell-passage"),
                                   key=lambda r: r["id"])
            row = calls["geometry-select-cells"]
            metadata = row["visualization"]["operation_trace"]
            assert metadata["capture_complete"] and metadata["entity_id"] == "plate"
            events = await event_pages(page, api, row)
            assert len(events) > 13
            assert len(events) == lookup["result"]["operation_trace"]["event_count"]
            assert any(event["action"] == "expand" for event in events)

            await page.goto(f"{url}/project/default/?call={row['id']}")
            detail = page.locator('.execution-detail[data-tool="geometry-select-cells"]')
            await expect(detail).to_be_visible()
            await expect(page.locator(".step-count")).to_have_text("步骤 1 / 4")
            controls = detail.get_by_label("递归事件回放")
            canvas = page.locator(".center canvas")

            async def check(index, recorded):
                event = recorded[index]
                await expect(controls).to_have_attribute("data-event-index", str(index))
                await expect(controls).to_have_attribute("data-event-action", event["action"])
                await expect(controls).to_have_attribute("data-event-depth", str(event["depth"]))
                await expect(controls).to_have_attribute("data-event-morton", str(event["morton"]))
                await expect(canvas).to_have_attribute("data-review-cell", f"{event['depth']}:{event['morton']}")
                await expect(canvas).to_have_attribute("data-review-parent-boxes", "1" if event["depth"] > 0 else "0")
                assert int(await canvas.get_attribute("data-review-boxes")) > 0
                lines = "15" if event["action"] == "expand" and event["reason"] == "stored_children" else "0"
                await expect(canvas).to_have_attribute("data-review-subdivision-lines", lines)

            await check(0, events)
            await controls.get_by_role("button", name="下一个事件").click()
            await check(1, events)
            await controls.get_by_role("button", name="最后一个事件").click()
            await check(len(events) - 1, events)
            await controls.get_by_role("button", name="首个事件").click()
            await check(0, events)

            measure_row = calls["geometry-measure-cells"]
            phases = measure_row["visualization"]["operation_trace"]["atoms"]
            assert [p["operation"] for p in phases] == ["geometry-select-cells", "accumulate-cell-volume"]
            start = phases[1]["start"]
            assert start == phases[0]["count"] > 0 and phases[1]["count"] > 1
            measurement_events = await event_pages(page, api, measure_row)
            first = measurement_events[start]
            last = measurement_events[-1]
            assert first["action"] == last["action"] == "accumulate"
            assert last["volume_total_m3"] == measured["result"]["volume_interval_m3"]
            page_slice = await page.request.get(f"{api}/{measure_row['id']}/events", params={"offset": start, "limit": 1})
            assert page_slice.ok and (await page_slice.json())["events"] == [first]
            clearance_row = calls["geometry-measure-cell-clearance"]
            clearance_events = await event_pages(page, api, clearance_row)
            witness_indices = [index for index, event in enumerate(clearance_events)
                               if event.get("evidence", {}).get("segments")]
            assert witness_indices, [(event.get("action"), event.get("reason")) for event in clearance_events]
            witness_index = witness_indices[0]
            assert clearance_row["event_keyframes"]["witness"] == witness_index
            witness_event = clearance_events[witness_index]
            assert witness_event["distance_unit"] == "m"
            assert {target["role"] for target in witness_event["targets"]} == {"moving", "obstacle"}
            assert len(witness_event["evidence"]["segments"]) == 1
            assert abs(sum((a - b) ** 2 for a, b in zip(*witness_event["evidence"]["segments"][0])) ** .5 -
                       witness_event["upper_witness_m"]) < 1e-9
            await page.goto(f"{url}/project/default/?call={clearance_row['id']}")
            clearance_detail = page.locator('.execution-detail[data-tool="geometry-measure-cell-clearance"]')
            controls = clearance_detail.get_by_label("操作事件回放")
            await expect(controls).to_be_visible(timeout=15000)
            await expect(controls).to_have_attribute("data-event-index", "0")
            await controls.get_by_label("播放速度").select_option("4")
            await controls.evaluate("""element => {
                element.playedPositions = new Set([0]);
                const observer = new MutationObserver(() => {
                    const index = element.getAttribute("data-event-index");
                    if (index !== null) element.playedPositions.add(Number(index));
                });
                observer.observe(element, {attributes: true, attributeFilter: ["data-event-index"]});
            }""")
            await controls.get_by_role("button", name="播放事件").click()
            await expect(controls).to_have_attribute("data-event-index", str(len(clearance_events) - 1), timeout=30000)
            played_positions = await controls.evaluate("element => [...element.playedPositions]")
            assert witness_index in played_positions and len(played_positions) < 30, played_positions
            await seek_event(controls, witness_index)
            await expect(controls).to_have_attribute("data-event-index", str(witness_index))
            await expect(controls.get_by_label("当前关键事件")).to_contain_text("首次取得几何见证")
            canvas = page.locator(".center canvas")
            await expect(canvas).to_have_attribute("data-review-moving-targets", "1")
            await expect(canvas).to_have_attribute("data-review-obstacle-targets", "1")
            await expect(canvas).to_have_attribute("data-review-segments", "1")
            await expect(page.get_by_text("当前材料点见证上界", exact=False).first).to_be_visible()
            await page.goto(f"{url}/project/default/?call={measure_row['id']}")
            detail = page.locator('.execution-detail[data-tool="geometry-measure-cells"]')
            controls = detail.get_by_label("递归事件回放")
            await expect(page.locator(".step-count")).to_have_text("步骤 1 / 4")
            await seek_event(controls, start)
            await check(start, measurement_events)
            raw_volume = controls.locator("details").filter(has_text="查看原始体积区间")
            await raw_volume.locator("summary").click()
            volumes = raw_volume.locator('dl[aria-label="事件体积证据"] dd')
            for index, item in enumerate(("volume_delta_m3", "volume_total_m3")):
                value = await volumes.nth(index).inner_text()
                assert value.endswith(" m³") and json.loads(value.removesuffix(" m³")) == first[item]
            await controls.get_by_role("button", name="最后一个事件").click()
            await check(len(measurement_events) - 1, measurement_events)
            raw_volume = controls.locator("details").filter(has_text="查看原始体积区间")
            await expect(raw_volume.locator("summary")).to_have_text("查看原始体积区间")
            if not await raw_volume.evaluate("element => element.open"):
                await raw_volume.locator("summary").click()
            total = await volumes.last.inner_text()
            assert json.loads(total.removesuffix(" m³")) == measured["result"]["volume_interval_m3"]
            for result, row in zip(passage_runs, passage_calls, strict=True):
                trace_meta = row["visualization"]["operation_trace"]
                call_id = row["id"]
                assert row["visualization"]["outcome"] == ("unresolved" if result["status"] == "unresolved" else "completed")
                stored = await event_pages(page, api, row)
                phases = trace_meta["atoms"]
                assert [phase["operation"] for phase in phases] == ["geometry-select-cells", "search-void", "passage-path"]
                path = stored[phases[-1]["start"]:]
                assert [{"depth": e["depth"], "morton": e["morton"]} for e in path] == result["witness_path"]
                assert [e["previous_cell"] for e in path[1:]] == result["witness_path"][:-1]
                await page.goto(f"{url}/project/default/?call={call_id}")
                controls = page.locator('section[aria-label="递归事件回放"][data-event-index]').last
                await expect(controls.locator("[data-passage-status]")).to_have_attribute("data-passage-status", result["status"])
                if path:
                    await seek_event(controls, phases[-1]["start"])
                    await check(phases[-1]["start"], stored)
                    await expect(canvas).to_have_attribute("data-review-segments", "0")
                    await controls.get_by_role("button", name="下一个事件").click()
                    await check(phases[-1]["start"] + 1, stored)
                    await expect(canvas).to_have_attribute("data-review-segments", "2")
                    assert path[1]["reason"] == ("certain_empty_path" if result["status"] == "through" else "possible_void_path")
                else:
                    assert result["status"] == "blocked"
                    assert phases[-1]["count"] == 0 and phases[-1]["start"] == len(stored)
                    slider = controls.get_by_role("slider", name=re.compile("事件序号$"))
                    await expect(slider).to_have_attribute("max", str(len(stored)))
            # A step observation opens its recorded traversal. Only one player owns
            # the scene and the last event advances to the next recorded operation.
            entry = page.locator(f'.step-observations button[data-call-id="{measure_row["id"]}"]')
            group = entry.locator("xpath=ancestor::details[1]")
            if not await group.evaluate("details => details.open"):
                await group.locator("summary").click()
            await entry.click()
            history = page.get_by_label("操作过程回放")
            await expect(history).to_have_attribute("data-call-id", str(measure_row["id"]))
            controls = history.get_by_label("递归事件回放")
            await expect(page.get_by_label("递归事件回放")).to_have_count(1)
            await check(0, measurement_events)
            await controls.get_by_role("button", name="最后一个事件").click()
            await check(len(measurement_events) - 1, measurement_events)
            await history.get_by_role("button", name="继续过程回放").click()
            batch = history.get_by_role("region", name="连续检查概览")
            await expect(batch).to_be_visible()
            await batch.get_by_text("查看 3 次调用", exact=True).click()
            await expect(history.get_by_role("button", name="继续过程回放")).to_be_visible()
            await batch.locator(f'button[data-call-id="{passage_calls[1]["id"]}"]').click()
            await expect(history).to_have_attribute("data-call-id", str(passage_calls[1]["id"]))
            await expect(history.get_by_label("递归事件回放")).to_be_visible()
            await history.get_by_role("button", name="返回本组概览").click()
            await expect(batch).to_be_visible()
            state = (await operation(client, "state_read", "确认事件回看只影响浏览位置"))["state"]
            assert (state["head"], state["revision"]) == (4, moved["state"]["revision"])
            assert not errors, errors
            print(f"Chromium replayed {len(events)} selection events, {len(measurement_events)} volume events, "
                  f"{len(clearance_events)} paired-distance events and three passage verdicts; edit cursor stayed at main/4.")
        finally:
            await browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chrome", help="path to an installed Chromium browser")
    args = parser.parse_args()
    with TemporaryDirectory() as directory, workbench(Path(directory)) as address:
        asyncio.run(verify(address, args.chrome))
