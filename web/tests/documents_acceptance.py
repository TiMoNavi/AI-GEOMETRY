"""Run against an isolated workbench to verify two browser files and disk round-trip."""

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright


def verify(browser, url, directory):
    context = browser.new_context(viewport={"width": 1440, "height": 900}, accept_downloads=True)
    first = context.new_page()
    second = context.new_page()
    suffix = uuid4().hex[:8]

    def state_for(page, doc_id):
        return page.request.post(f"{url.rstrip('/')}/api/documents/{doc_id}/tools/call",
            data={"tool": "history_read", "args": {"limit": 0}}).json()["state"]

    def create(page, label):
        page.goto(url)
        page.get_by_role("button", name="工程文件", exact=True).click()
        page.get_by_label("新工程名称").fill(label)
        page.get_by_role("button", name="新建空白工程").click()
        page.wait_for_url("**/?document=*")
        expect(page.locator(".headline-stats b").first).to_have_text("0")
        return parse_qs(urlparse(page.url).query)["document"][0]

    try:
        a = create(first, f"样稿 A {suffix}")
        b = create(second, f"样稿 B {suffix}")
        assert a != b
        first.get_by_role("button", name="生成 3×3×3 方块堆").click()
        expect(first.locator(".headline-stats b").first).to_have_text("27")
        expect(second.locator(".headline-stats b").first).to_have_text("0")
        second.get_by_label("场景物体 ID").fill("document-model")
        second.get_by_role("button", name="导入并加入场景").click()
        expect(second.locator(".headline-stats b").first).to_have_text("1", timeout=30000)
        expect(first.locator(".headline-stats b").nth(1)).to_have_text("0")
        second.wait_for_function("Number(document.querySelector('canvas').dataset.modelProxyCount) > 0")
        canvas = second.locator("canvas")
        box = canvas.bounding_box()
        hit = {"x": box["width"] / 2, "y": box["height"] / 2}
        second.locator(".lod-control input").fill("3")
        for _ in range(3):
            canvas.click(position=hit)
        expect(second.locator(".region-card")).to_have_attribute("data-depth", "4")
        expect(second.locator(".region-card")).to_have_attribute("data-part", "A002")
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
        assert first.url != second.url and f"document={a}" in first.url and f"document={b}" in second.url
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
        second.get_by_label("打开本地 .angrid 工程文件").set_input_files(file)
        second.wait_for_function("(source) => new URL(location.href).searchParams.get('document') !== source", arg=b)
        expect(second.locator(".step-count")).to_have_text(f"步骤 {state['head']} / {state['tip']}")
        expect(second.locator(".headline-stats b").first).to_have_text("1")
        copy_id = parse_qs(urlparse(second.url).query)["document"][0]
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
        second.goto(f"{url.rstrip('/')}/?document={b}")
        expect(second.locator(".step-count")).to_have_text(f"步骤 {state['head']} / {state['tip']}")
        expect(second.locator(".headline-stats b").first).to_have_text("1")
        expect(first.locator(".step-count")).to_have_text("步骤 1 / 1")
        print("Two concurrent project files stayed isolated. GLB assets, recursive focus and branch histories survived .angrid export/import.")
    finally:
        context.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True)
    parser.add_argument("--chrome")
    args = parser.parse_args()
    with TemporaryDirectory() as temp, sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=args.chrome, headless=True,
            args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        try:
            verify(browser, args.url, Path(temp))
        finally:
            browser.close()
