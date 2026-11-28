"""Replay persisted cell traversal events in Chromium against an isolated workbench."""

import argparse
import asyncio
import json
from pathlib import Path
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
    assert len(events) == chunk["total"] == row["visualization"]["operation_trace"]["event_count"]
    return events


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
                                   branch="main", step=1, trace_id=trace)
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
        moved = await operation(client, "translate", "移动板件以核对旧快照回放",
                                ids=["plate"], delta=[.25, 0, 0], unit="m", base_version=1,
                                call_id="move-plate", expected_revision=placed["state"]["revision"])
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
            await expect(page.locator(".step-count")).to_have_text("步骤 1 / 2")
            controls = detail.get_by_label("递归事件回放")
            canvas = page.locator(".center canvas")

            async def check(index, recorded):
                event = recorded[index]
                await expect(controls).to_have_attribute("data-event-index", str(index))
                await expect(controls).to_have_attribute("data-event-action", event["action"])
                await expect(controls).to_have_attribute("data-event-depth", str(event["depth"]))
                await expect(controls).to_have_attribute("data-event-morton", str(event["morton"]))
                await expect(canvas).to_have_attribute("data-review-cell", f"{event['depth']}:{event['morton']}")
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
            await page.goto(f"{url}/project/default/?call={measure_row['id']}")
            detail = page.locator('.execution-detail[data-tool="geometry-measure-cells"]')
            controls = detail.get_by_label("递归事件回放")
            await expect(page.locator(".step-count")).to_have_text("步骤 1 / 2")
            await controls.get_by_role("combobox", name="原子操作").select_option(str(start))
            await check(start, measurement_events)
            raw_volume = controls.locator("details").first
            await raw_volume.locator("summary").click()
            volumes = controls.get_by_label("事件体积证据").locator("dd")
            for index, item in enumerate(("volume_delta_m3", "volume_total_m3")):
                value = await volumes.nth(index).inner_text()
                assert value.endswith(" m³") and json.loads(value.removesuffix(" m³")) == first[item]
            await controls.get_by_role("button", name="最后一个事件").click()
            await check(len(measurement_events) - 1, measurement_events)
            raw_volume = controls.locator("details").first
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
                controls = page.get_by_label("递归事件回放")
                await expect(controls.locator("[data-passage-status]")).to_have_attribute("data-passage-status", result["status"])
                if path:
                    await controls.get_by_role("combobox", name="原子操作").select_option(str(phases[-1]["start"]))
                    await check(phases[-1]["start"], stored)
                    await expect(canvas).to_have_attribute("data-review-segments", "0")
                    await controls.get_by_role("button", name="下一个事件").click()
                    await check(phases[-1]["start"] + 1, stored)
                    await expect(canvas).to_have_attribute("data-review-segments", "2")
                    assert path[1]["reason"] == ("certain_empty_path" if result["status"] == "through" else "possible_void_path")
                else:
                    assert result["status"] == "blocked"
                    await expect(controls.locator("option").last).to_have_js_property("disabled", True)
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
            await expect(history).to_have_attribute("data-call-id", str(passage_calls[0]["id"]))
            await history.get_by_role("button", name="暂停过程回放").click()
            state = (await operation(client, "state_read", "确认事件回看只影响浏览位置"))["state"]
            assert (state["head"], state["revision"]) == (2, moved["state"]["revision"])
            assert not errors, errors
            print(f"Chromium replayed {len(events)} selection events and both measurement phases "
                  f"({len(measurement_events)} events) plus three passage verdicts at main/1; edit cursor stayed at main/2.")
        finally:
            await browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chrome", help="path to an installed Chromium browser")
    args = parser.parse_args()
    with TemporaryDirectory() as directory, workbench(Path(directory)) as address:
        asyncio.run(verify(address, args.chrome))
