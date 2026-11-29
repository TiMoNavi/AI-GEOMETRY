"""Run against an isolated workbench to verify two browser files and disk round-trip."""

import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
import math
import re
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from urllib.parse import urljoin, urlparse
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from tests.test_mcp import call_operation, mcp_client


def project_id_from_url(url):
    match = re.fullmatch(r"/project/(default|[0-9a-f]{32})/", urlparse(url).path)
    assert match, url
    return match.group(1)


def call_project_tool(page, tool, args):
    endpoint = f"/api/documents/{project_id_from_url(page.url)}/tools/call"
    return page.request.post(urljoin(page.url, endpoint), data={"tool": tool, "args": args}).json()


async def inspect_project(url, project_id, trace_id):
    async with mcp_client(url, document=project_id, profile="full") as client:
        snapshot = await call_operation(client, "state_read", {"trace_id": trace_id})
        assert not snapshot.isError, snapshot.content
        entity_id = snapshot.structuredContent["result"]["world"]["entities"][0]["id"]
        bounds = await call_operation(client, "query_entity_bounds", {"entity_id": entity_id, "trace_id": trace_id})
        assert not bounds.isError, bounds.content


def verify_live_catalog(page):
    url = urljoin(page.url, "/")
    label = "MCP 新建工程 " + uuid4().hex[:8]

    async def create():
        async with mcp_client(url, document="default") as client:
            reply = await call_operation(client, "history_read", {"limit": 0})
            state = reply.structuredContent["state"]
            reply = await call_operation(client, "create_project", {"name": label, "call_id": uuid4().hex,
                "session_id": state["session_id"], "expected_revision": state["revision"]})
            assert not reply.isError, reply.content
            return reply.structuredContent["result"]["document"]["id"]

    with ThreadPoolExecutor(max_workers=1) as worker:
        doc_id = worker.submit(asyncio.run, create()).result()
    row = page.get_by_role("link", name=f"打开 {label}", exact=True)
    expect(row).to_be_visible(timeout=7000)
    assert row.get_attribute("href") == urljoin(url, f"/project/{doc_id}/")


def verify_shared_view(editor, viewer):
    status = viewer.get_by_role("status", name="工程编辑状态")
    expect(status).to_contain_text("只读浏览", timeout=10000)
    expect(viewer.locator("canvas")).to_be_visible()
    expect(viewer.locator(".headline-stats b").first).to_have_text("27")
    expect(viewer.get_by_role("button", name="撤销", exact=True)).to_be_disabled()

    viewer.get_by_role("button", name="上一步", exact=True).click()
    expect(viewer.locator(".step-count")).to_have_text("步骤 0 / 1")
    expect(viewer.locator(".headline-stats b").first).to_have_text("0")
    expect(editor.locator(".step-count")).to_have_text("步骤 1 / 1")
    assert call_project_tool(viewer, "history_read", {"limit": 0})["state"]["head"] == 1
    viewer.get_by_role("button", name="返回当前步骤", exact=True).click()
    expect(viewer.locator(".step-count")).to_have_text("步骤 1 / 1")

    # Run stdio MCP on its own event loop alongside Playwright's synchronous API.
    trace_id = "shared-view-" + uuid4().hex
    with ThreadPoolExecutor(max_workers=1) as worker:
        worker.submit(asyncio.run, inspect_project(urljoin(editor.url, "/"), project_id_from_url(editor.url), trace_id)).result()
    log = viewer.get_by_label("执行日志", exact=True)
    log.locator('button[data-tool="query_entity_bounds"][data-source="mcp"]').click()
    detail = viewer.get_by_label("执行详情", exact=True)
    expect(detail).to_contain_text(trace_id)
    expect(detail.locator('[data-stage="reply"]')).to_be_visible()
    detail.get_by_role("button", name="查看同一链路").click()
    chain = log.locator("button[data-tool]")
    expect(chain).to_have_count(2)
    expect(chain.nth(0)).to_have_attribute("data-tool", "state_read")
    expect(chain.nth(1)).to_have_attribute("data-tool", "query_entity_bounds")

    def move_cursor(page, button, tool, head):
        with page.expect_response(lambda response: response.url.endswith("/tools/call")
                                  and response.request.post_data_json.get("tool") == tool) as pending:
            page.get_by_role("button", name=button, exact=True).click()
        reply = pending.value.json()
        assert reply["status"] == "ok" and reply["state"]["head"] == head, reply
        expect(viewer.locator(".step-count")).to_have_text(f"步骤 {head} / 1")
        expect(viewer.locator(".headline-stats b").first).to_have_text("27" if head else "0")

    move_cursor(editor, "撤销", "history_undo", 0)
    expect(viewer.get_by_role("button", name="重做", exact=True)).to_be_disabled()
    move_cursor(editor, "重做", "history_redo", 1)
    editor.close()
    expect(viewer.get_by_role("button", name="撤销", exact=True)).to_be_enabled(timeout=40000)
    move_cursor(viewer, "撤销", "history_undo", 0)
    move_cursor(viewer, "重做", "history_redo", 1)
    print("A second tab replayed independently, inspected a two-call MCP trace, followed undo/redo "
          "and took over editing when the original editor closed.")


def verify_measurements(first, second):
    def history(page):
        response = call_project_tool(page, "history_read", {"limit": 0})
        assert response["status"] == "ok", response
        return response["state"]

    before = [history(first), history(second)]
    # Both projects are at main step 1. Only the second contains the imported
    # 2.5 m cube with its lower corner at world (0, 0, 0).
    args = {"branch": "main", "step": 1, "entity_id": "document-model", "part_id": "A002"}
    results = {}
    queries = [
        ("geometry-measure-surface-area", {}),
        ("geometry-measure-section", {"plane_point_m": [0, 0, 1.25], "plane_normal": [0, 0, 1]}),
        ("geometry-measure-projection-distance", {"gate_segment_m": [[3.5, 0], [3.5, 2.5]], "threshold_m": 1}),
    ]
    for name, parameters in queries:
        request = {**args, **parameters}
        found = call_project_tool(second, name, request)
        assert found["status"] == "ok", found
        results[name] = found["result"]
        if name == "geometry-measure-section":
            assert results[name]["complete_for_section"]
        else:
            assert results[name]["source_complete"]
        missing = call_project_tool(first, name, request)
        assert missing["status"] == "failed" and missing["error_code"] == "invalid_arguments", missing
        assert args["entity_id"] in missing["error"], missing

    surface = results["geometry-measure-surface-area"]
    section = results["geometry-measure-section"]
    distance = results["geometry-measure-projection-distance"]
    assert math.isclose(surface["surface_area_m2"], 37.5)
    assert section["area_status"] == "determined" and math.isclose(section["section_area_m2"], 6.25)
    assert distance["distance_interval_m"] == [1.0, 1.0] and distance["meets_threshold"] is True
    assert before == [history(first), history(second)]
    print("Project B cube: surface 37.5 m^2, section 6.25 m^2, projection distance 1 m. "
          "All three queries rejected the absent entity in A and preserved both histories.")


def verify_task_brief(browser, url):
    """Exercise the planner UI with deterministic agent responses; never call a provider."""
    with browser.new_context(viewport={"width": 1440, "height": 900}) as context:
        page = context.new_page()
        phase = "running"
        messages = []
        version = 1
        clarifications = []
        history = []
        solving = False
        statement = "检查两个零件能否装配。"
        constraints = "不得移动底座。"
        brief = {"tasks": ["检查配合"], "inputs": ["base.glb"], "unknowns": [], "constraints": [constraints],
                 "steps": ["确认底座和运动件"], "deliverables": ["配合结论"]}

        def create(route):
            if route.request.method != "POST":
                return route.continue_()
            data = route.request.post_data_json
            assert data["task_statement"] == statement and data["task_constraints"] == constraints
            assert data["task_attachments"] == [{"name": "base.glb", "data_url": "data:model/gltf-binary;base64,Z2xURg=="}]
            # Create only the empty test document; the planner endpoint below supplies its brief.
            response = page.request.post(route.request.url, data={"name": data["name"]})
            route.fulfill(response=response)

        def planner(route):
            nonlocal phase, version
            if route.request.method == "POST":
                request = route.request.post_data_json
                assert request["expected_version"] == version
                if "clarification" in request:
                    assert not solving
                    history.append({"brief_version": version, "created_at": 100 * version,
                                    "status": phase, "brief": brief, "error": None})
                    version += 1
                    if request["clarification"]:
                        clarifications.append({"version": version, "text": request["clarification"]})
                else:
                    assert phase == "failed"
                phase = "ready"
            route.fulfill(json={"status": phase, "created_at": 100 * version, "task_statement": statement,
                                "task_constraints": constraints, "original_constraints": constraints, "brief_version": version,
                                "planning_scene": {"branch": "main", "step": version, "entity_count": 1,
                                                   "models": [{"name": "base.glb", "entity_ids": ["base"]}]}
                                                  if phase == "ready" else None,
                                "clarifications": clarifications, "brief_history": history,
                                "attachment_names": ["base.glb"], "brief": brief if phase == "ready" else None,
                                "error": "模型连接中断" if phase == "failed" else None})

        def solver(route):
            nonlocal solving
            if route.request.method == "POST":
                request = route.request.post_data_json
                assert request["expected_version"] == version
                messages.append(request["message"])
                solving = True
            events = [{"role": "assistant", "event_type": "message", "content": "第一版报告。",
                       "trace_id": "first", "created_at": 150}] if messages and not solving else []
            turns = [{"trace_id": "first", "started_at": 110, "finished_at": 150, "status": "completed"}] if events else []
            review = {"run_id": "first", "brief_version": 1, "status": "passed", "rounds": []} if events else None
            route.fulfill(json={"configured": True, "codex_available": True, "model": "test-model", "events": events,
                                "turns": turns, "verification": review, "status": "running" if solving else "idle", "error": None,
                                "project_settings": {"import_voxel_size_m": .1, "minimum_cell_size_m": .001}})

        page.route("**/api/documents", create)
        page.route("**/api/documents/*/task-brief", planner)
        page.route("**/api/documents/*/agent", solver)
        page.goto(url)
        page.get_by_label("新工程名称").fill("拆题界面测试")
        expect(page.get_by_role("button", name="新建工程并拆题")).to_be_disabled()
        page.get_by_label("原始题面").fill(statement)
        page.get_by_label("补充限制（可选）").fill(constraints)
        page.get_by_label("任务附件").set_input_files({"name": "base.glb", "mimeType": "", "buffer": b"glTF"})
        page.get_by_role("button", name="新建工程并拆题").click()
        expect(page.get_by_text("正在准备工程模型与规划快照", exact=True).first).to_be_visible()
        expect(page.get_by_label("发送给工程 AI")).to_be_disabled()
        phase = "failed"
        expect(page.get_by_text("拆题失败", exact=False)).to_be_visible()
        page.get_by_role("button", name="重试本版拆题").click()
        expect(page.get_by_text("确认底座和运动件")).to_be_visible()
        page.get_by_text("查看原始输入").click()
        expect(page.get_by_text(statement, exact=True)).to_be_visible()
        assert not messages
        page.get_by_role("button", name="按清单开始解题").click()
        expect(page.get_by_role("button", name="停止 AI")).to_be_visible()
        assert len(messages) == 1
        page.get_by_text("重新理解提示词", exact=True).click()
        replan = page.get_by_role("button", name="根据当前模型重新拆题")
        expect(replan).to_be_disabled()
        solving = False
        expect(replan).to_be_enabled(timeout=10000)
        expect(page.get_by_label("独立验收", exact=True)).to_contain_text("验收通过")
        page.get_by_label("补充说明（可选）").fill("使用底座顶面为基准。")
        replan.click()
        expect(page.get_by_role("heading", name="拆题清单 · 第 2 版")).to_be_visible()
        expect(page.get_by_text("规划快照 · main 第 2 步", exact=False)).to_be_visible()
        expect(page.get_by_label("独立验收", exact=True)).to_have_count(0)
        expect(page.get_by_label("题目逐项验收", exact=True)).to_have_count(0)
        page.get_by_text("历次补充说明", exact=True).click()
        expect(page.get_by_text("第 2 版 · 使用底座顶面为基准。")).to_be_visible()
        page.get_by_text("查看历史清单", exact=True).click()
        expect(page.get_by_text("第 1 版", exact=True)).to_be_visible()
        expect(page.get_by_label("补充说明（可选）")).to_have_value("")
        replan.click()
        page.get_by_role("button", name="按第 3 版清单解题").click()
        assert len(messages) == 2 and "第 3 版" in messages[-1]
        assert clarifications == [{"version": 2, "text": "使用底座顶面为基准。"}]


def verify(browser, url, directory, second_url=None):
    second_url = second_url or url
    context = browser.new_context(viewport={"width": 1440, "height": 900}, accept_downloads=True)
    first = context.new_page()
    second = context.new_page()
    suffix = uuid4().hex[:8]

    def state_for(page, doc_id):
        return page.request.post(f"{url.rstrip('/')}/api/documents/{doc_id}/tools/call",
            data={"tool": "history_read", "args": {"limit": 0}}).json()["state"]

    def create(page, label, frontend_url):
        response = page.request.post(f"{frontend_url.rstrip('/')}/api/documents", data={"name": label})
        assert response.status == 201
        doc_id = response.json()["document"]["id"]
        page.goto(f"{frontend_url.rstrip('/')}/project/{doc_id}/")
        expect(page.locator(".headline-stats b").first).to_have_text("0")
        return doc_id

    try:
        homepage_requests = []
        def observe_home(request):
            path = urlparse(request.url).path
            if path.startswith("/api/"):
                homepage_requests.append((request.method, path))

        first.on("request", observe_home)
        def unavailable(route):
            if first.evaluate("Boolean(window.retryingCatalog)"):
                route.continue_()
            else:
                route.fulfill(status=503, json={"error": "工程目录暂时不可用"})
        first.route("**/api/documents", unavailable)
        first.goto(url)
        expect(first.get_by_role("alert")).to_contain_text("工程目录暂时不可用")
        # Let the retry button trigger recovery even if a catalog timer fires
        # while Playwright is locating the button.
        first.evaluate("""() => document.querySelector('.library-error button')
            .addEventListener('click', () => { window.retryingCatalog = true }, {capture: true})""")
        with first.expect_response(lambda response: response.ok and urlparse(response.url).path == "/api/documents") as loaded:
            first.get_by_role("button", name="重试", exact=True).click()
        catalog = loaded.value.json()
        first.unroute("**/api/documents", unavailable)
        expect(first.locator(".library-storage dd")).to_have_text([
            catalog["project_directory"] or "临时工作区",
            catalog["default_document_path"] or "临时工作区",
        ])
        default_row = first.locator('li[data-document-id="default"]')
        expect(default_row).to_be_visible()
        expect(first.locator("canvas")).to_have_count(0)
        assert set(homepage_requests) == {("GET", "/api/documents")}, homepage_requests
        first.remove_listener("request", observe_home)
        default_row.get_by_role("link", name=re.compile(r"^打开 ")).click()
        expect(first).to_have_url(re.compile(r"/project/default/$"))
        expect(first.locator("canvas")).to_be_visible()
        first.get_by_role("link", name="返回工程列表", exact=True).click()
        expect(first).to_have_url(url.rstrip("/") + "/")
        expect(default_row).to_be_visible()
        verify_live_catalog(first)

        a = create(first, f"样稿 A {suffix}", url)
        b = create(second, f"样稿 B {suffix}", second_url)
        assert a != b
        first.get_by_role("button", name="生成 3×3×3 方块堆").click()
        expect(first.locator(".headline-stats b").first).to_have_text("27")
        library = context.new_page()
        library.goto(second_url)
        with library.expect_popup() as opened:
            library.get_by_role("link", name=f"在新标签页打开 样稿 A {suffix}", exact=True).click()
        viewer = opened.value
        expect(viewer).to_have_url(re.compile(f"/project/{a}/$"))
        library.close()
        verify_shared_view(first, viewer)
        first = viewer
        expect(second.locator(".headline-stats b").first).to_have_text("0")
        second.get_by_label("场景物体 ID").fill("document-model")
        second.get_by_role("button", name="导入并加入场景").click()
        expect(second.locator(".headline-stats b").first).to_have_text("1", timeout=30000)
        expect(first.locator(".headline-stats b").nth(1)).to_have_text("0")
        verify_measurements(first, second)
        second.get_by_role("button", name="查看立方格", exact=True).click()
        second.wait_for_function("Number(document.querySelector('canvas').dataset.modelProxyCount) > 0")
        canvas = second.locator("canvas")
        box = canvas.bounding_box()
        hit = {"x": box["width"] / 2, "y": box["height"] / 2}
        second.locator(".lod-control input").fill("3")
        second.get_by_label("选区粒度", exact=True).fill("4")
        card = second.locator(".region-card")
        for depth in (None, 2, 4):
            canvas.click(position=hit)
            if depth is None:
                expect(card).to_have_attribute("data-kind", "entity")
            else:
                expect(card).to_have_attribute("data-depth", str(depth))
            expect(card).to_contain_text("AI 共享选区")
        expect(card).to_have_attribute("data-part", "A002")
        second.get_by_role("button", name="选中整个物体").click()
        second.get_by_label("X 位移（米）").fill("0.5")
        second.get_by_role("button", name="移动选区").click()
        moved = state_for(second, b)
        expect(second.locator(".step-count")).to_have_text(f"步骤 {moved['head']} / {moved['tip']}")
        assert moved["head"] > 1
        second.get_by_role("button", name="撤销", exact=True).click()
        undone = state_for(second, b)
        assert undone["head"] == moved["head"] - 1 and undone["tip"] == moved["tip"]
        second.get_by_label("X 位移（米）").fill("-0.5")
        second.get_by_role("button", name="移动选区").click()
        state = state_for(second, b)
        assert state["branch"] != "main"
        expect(first.locator(".headline-stats b").first).to_have_text("27")
        assert first.url != second.url and f"/project/{a}/" in first.url and f"/project/{b}/" in second.url
        second.reload()
        expect(second.locator(".step-count")).to_have_text(f"步骤 {state['head']} / {state['tip']}")
        # The most recent model focus survives in its bound historical snapshot.
        focus = second.request.post(f"{url.rstrip('/')}/api/documents/{b}/tools/call",
                                    data={"tool": "read_region_focus", "args": {"branch": "main", "step": 1}})
        focus_json = focus.json()
        assert focus_json["status"] == "ok" and focus_json["result"]["matches_snapshot"]
        assert focus_json["result"]["focus"]["asset_ref"]
        second.get_by_role("button", name="工程文件", exact=True).click()
        with second.expect_download() as capture:
            second.get_by_role("link", name="下载当前工程文件").click()
        assert capture.value.suggested_filename.endswith(".angrid")
        file = directory / "reopened.angrid"
        capture.value.save_as(file)
        with file.open("rb") as stream:
            assert stream.read(16) == b"SQLite format 3\x00"
        second.get_by_role("button", name="关闭工程窗口").click()
        second.get_by_role("link", name="返回工程列表", exact=True).click()
        expect(second.get_by_role("heading", name="工程列表", exact=True)).to_be_visible()
        second.get_by_label("打开本地 .angrid 工程文件").set_input_files(file)
        second.wait_for_function("location.pathname.startsWith('/project/') && location.pathname.endsWith('/')")
        expect(second.locator(".step-count")).to_have_text(f"步骤 {state['head']} / {state['tip']}")
        expect(second.locator(".headline-stats b").first).to_have_text("1")
        copy_id = project_id_from_url(second.url)
        assert copy_id not in (a, b)
        imported_state = second.request.post(f"{url.rstrip('/')}/api/documents/{copy_id}/tools/call",
            data={"tool": "state_read", "args": {"branch": "main", "step": 1}}).json()["result"]
        assert len(imported_state["geometry_assets"]) == 1
        assert imported_state["world"]["entities"][0]["geometry_ref"] in imported_state["geometry_assets"]
        imported_focus = second.request.post(f"{url.rstrip('/')}/api/documents/{copy_id}/tools/call",
            data={"tool": "read_region_focus", "args": {"branch": "main", "step": 1}}).json()["result"]
        assert imported_focus["matches_snapshot"] and imported_focus["focus"] == focus_json["result"]["focus"]
        imported_history = second.request.post(f"{url.rstrip('/')}/api/documents/{copy_id}/tools/call",
            data={"tool": "history_read", "args": {"limit": 0}}).json()
        assert imported_history["status"] == "ok"
        assert len(imported_history["state"]["branches"]) > 1
        assert imported_history["state"]["branch"] != "main"
        second.goto(f"{second_url.rstrip('/')}/?document={b}")
        expect(second.locator(".step-count")).to_have_text(f"步骤 {state['head']} / {state['tip']}")
        expect(second.locator(".headline-stats b").first).to_have_text("1")
        expect(first.locator(".step-count")).to_have_text("步骤 1 / 1")
        print("Two concurrent project files stayed isolated. GLB assets, recursive focus and branch histories survived .angrid export/import.")
    finally:
        context.close()
    verify_task_brief(browser, url)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True)
    parser.add_argument("--second-url")
    parser.add_argument("--chrome")
    args = parser.parse_args()
    with TemporaryDirectory() as temp, sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=args.chrome, headless=True,
            args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        try:
            verify(browser, args.url, Path(temp), args.second_url)
        finally:
            browser.close()
