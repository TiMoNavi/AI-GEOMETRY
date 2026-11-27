"""Exercise octree inspection, refinement, part editing and source GLB downloads in Chromium."""

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from playwright.sync_api import expect, sync_playwright
import trimesh

from native_geometry_acceptance import ROOT, workbench


def verify(browser, url, directory):
    source = trimesh.load(ROOT / "competition/AI-Geometry-Models/GLTF/AI_Geometry_Input.glb",
                          force="scene", process=False)
    original = source.geometry[source.graph["B002"][1]].copy()
    # Import places the selected nodes' aggregate minimum at the asset origin
    # in Z-up. In exported Y-up space the third origin coordinate is a maximum.
    selected = [source.geometry[source.graph[name][1]].bounds for name in ("A002", "B002")]
    shift = [-min(b[0, 0] for b in selected), -min(b[0, 1] for b in selected), -max(b[1, 2] for b in selected)]
    original.apply_translation(shift)
    with browser.new_context(viewport={"width": 1500, "height": 980}, accept_downloads=True) as context:
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(f"{url.rstrip('/')}/project/default/")
        expect(page.locator(".step-count")).to_have_text("步骤 0 / 0")
        panel = page.locator("details.native-tools")

        def action(button, tool, write=False):
            with page.expect_response(lambda r: r.url.endswith("/tools/call")
                                      and r.request.post_data_json.get("tool") == tool, timeout=60000) as pending:
                page.get_by_role("button", name=button, exact=True).click()
            reply = pending.value.json()
            assert reply["status"] == "ok", (tool, reply.get("error"))
            if write:
                state = reply["state"]
                expect(page.locator(".step-count")).to_have_text(f"步骤 {state['head']} / {state['tip']}")
            return reply

        def choose(tool, entity, part=None):
            if panel.get_attribute("open") is None:
                panel.locator("summary").click()
            menu = panel.get_by_role("combobox", name="操作", exact=True)
            expect(menu.locator(f'option[value="{tool}"]')).to_be_enabled()
            menu.select_option(tool)
            panel.get_by_role("combobox", name="目标实体", exact=True).select_option(entity)
            if part:
                panel.get_by_role("combobox", name="目标部件", exact=True).select_option(part)

        def download(entity, filename):
            choose("model-export-geometry", entity)
            panel.get_by_label("表面依据").select_option("source")
            expect(panel.get_by_label("部件处理")).to_have_value("parts")
            with page.expect_download() as pending:
                action("下载 GLB", "model-export-geometry")
            path = directory / filename
            pending.value.save_as(path)
            return trimesh.load(path, force="scene", process=False).to_mesh()

        page.get_by_label("模型部件 ID").fill("A002,B002")
        page.get_by_label("模型体素边长（米）").fill("0.25")
        page.get_by_label("场景物体 ID").fill("fixture")
        action("导入并加入场景", "instantiate_geometry_asset", write=True)
        choose("geometry-observe-cells", "fixture", "B002")
        node = panel.locator(".cell-explorer > output")
        children = panel.locator(".cell-children button")
        expect(children).to_have_count(8)
        root_text = node.inner_text()
        while node.get_attribute("data-state") == "mixed":
            depth = int(node.get_attribute("data-depth"))
            mixed = panel.locator('.cell-children [data-state="mixed"]')
            (mixed.first if mixed.count() else panel.locator('.cell-children [data-state="boundary"]').first).click()
            expect(node).to_have_attribute("data-depth", str(depth + 1))
        expect(node).to_have_attribute("data-state", "boundary")
        depth, morton = int(node.get_attribute("data-depth")), int(node.get_attribute("data-morton"))
        old_node = node.inner_text()
        surface = action("读取边界格局部面", "geometry-read-cell-surface")["result"]
        assert surface["candidate_count"] >= surface["returned_patch_count"] > 0
        expect(panel.locator(".cell-surface details")).to_have_count(surface["returned_patch_count"])
        focused = action("在场景共享此格", "set_region_focus")["result"]["focus"]
        assert (focused["part_id"], focused["depth"], focused["morton"]) == ("B002", depth, morton)
        panel.get_by_role("button", name="返回父格", exact=True).click()
        expect(node).to_have_attribute("data-depth", str(depth-1))
        panel.get_by_role("button", name="转到场景共享格", exact=True).click()
        expect(node).to_have_text(old_node)
        receipt = action("细化此格一层", "geometry-refine-region", write=True)["result"]["step"]["geometry_edit"]
        assert receipt["splits"] == 1 and not receipt["unresolved_boundary_leaves"]
        expect(page.get_by_text("细分 1 格 · 未决 0 格")).to_be_visible()
        # The old boundary address now contains eight observable subcells.
        expect(node).to_have_attribute("data-morton", str(morton))
        expect(node).to_have_attribute("data-state", "mixed")
        expect(children).to_have_count(8)

        choose("geometry-extract-part", "fixture", "B002")
        panel.get_by_label("新实体 ID").fill("base")
        action("提取为独立实体", "geometry-extract-part", write=True)
        choose("geometry-observe-cells", "fixture", "A002")
        expect(panel.get_by_label("目标部件").locator("option")).to_have_count(1)
        extracted = download("base", "base.glb")
        assert len(extracted.faces) == len(original.faces) == 60
        np.testing.assert_allclose(extracted.bounds, original.bounds, atol=1e-6)
        np.testing.assert_allclose(extracted.volume, original.volume, rtol=1e-6)

        choose("geometry-split-part", "base", "B002")
        panel.get_by_label("正侧新实体 ID").fill("right")
        panel.get_by_label("平面上一点（局部米） X").fill("6.5")
        action("用平面拆分部件", "geometry-split-part", write=True)
        negative, positive = download("base", "negative.glb"), download("right", "positive.glb")
        for half in (negative, positive):
            half.merge_vertices()
            assert half.is_watertight and half.is_winding_consistent
        np.testing.assert_allclose([negative.bounds[1, 0], positive.bounds[0, 0]], [6.5, 6.5], atol=1e-6)
        np.testing.assert_allclose(negative.volume + positive.volume, original.volume, rtol=1e-6)
        page.reload()
        expect(page.locator(".step-count")).to_have_text("步骤 4 / 4")
        page.get_by_role("button", name="上一步").click()
        expect(page.locator(".step-count")).to_have_text("步骤 3 / 4")
        choose("geometry-observe-cells", "base", "B002")
        expect(node).to_have_text(root_text)
        page.get_by_role("button", name="上一步").click()
        page.get_by_role("button", name="上一步").click()
        expect(page.locator(".step-count")).to_have_text("步骤 1 / 4")
        choose("geometry-observe-cells", "fixture", "B002")
        expect(node).to_have_attribute("data-depth", "0")
        for level in range(1, depth + 1):
            key = morton // 8**(depth - level)
            panel.locator(f'.cell-children [data-morton="{key}"]').click()
            expect(node).to_have_attribute("data-depth", str(level))
        expect(node).to_have_text(old_node)
        expect(panel.get_by_role("button", name="细化此格一层")).to_have_count(0)
        expect(panel.get_by_role("combobox", name="操作", exact=True).locator('option[value="geometry-split-part"]')).to_have_js_property("disabled", True)
        assert not errors, errors
        print(f"B002: {root_text} -> {old_node}, {surface['returned_patch_count']} clipped patches; "
              f"1 subdivision, 8 children; {len(extracted.faces)} source triangles. "
              f"Split at x=6.5 m: {negative.volume:.8f} + {positive.volume:.8f} = {original.volume:.8f} m3.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chrome")
    args = parser.parse_args()
    with TemporaryDirectory() as temp, workbench(Path(temp)) as url, sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=args.chrome, headless=True,
            args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        try:
            verify(browser, url, Path(temp))
        finally:
            browser.close()
