"""Exercise connected-component splitting, isolated views and readable slices on a disposable GLB."""

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright
import trimesh

from native_geometry_acceptance import ROOT, workbench


def verify(page, url, path):
    page.goto(f"{url}/project/default/")
    page.get_by_role("tab", name="工具调用").click()
    page.get_by_label("GLB 模型路径").fill(str(path))
    page.get_by_label("模型部件 ID").fill("pair")
    page.get_by_label("模型体素边长（米）").fill("0.2")
    page.get_by_label("场景物体 ID").fill("fixture")
    page.get_by_role("button", name="导入并加入场景").click()
    expect(page.locator(".step-count")).to_have_text("步骤 1 / 1", timeout=60000)
    tools = page.locator("details.native-tools")
    if tools.get_attribute("open") is None:
        tools.locator(":scope > summary").click()
    menu = tools.get_by_role("combobox", name="操作", exact=True)
    menu.select_option("geometry-observe-cells")
    tools.get_by_text("局部字符切片", exact=True).click()
    tools.get_by_role("button", name="读取中心切片").click()
    expect(tools.get_by_label("格状态切片")).to_be_visible()
    menu.select_option("geometry-split-components")
    tools.get_by_role("button", name="预览拆件").click()
    expect(tools.get_by_text("可独立提取 2 件")).to_be_visible()
    expect(tools.locator(".component-split details")).to_have_count(2)
    tools.get_by_role("button", name="拆为独立子件").click()
    expect(page.locator(".step-count")).to_have_text("步骤 2 / 2", timeout=60000)
    page.get_by_role("button", name="多视图", exact=True).click()
    gallery = page.get_by_role("dialog", name="多视角图像")
    gallery.get_by_label("取景对象").select_option("fixture-component-2")
    gallery.get_by_label("取景部件").select_option("pair")
    gallery.get_by_label("图像布局").select_option("sheet")
    picture = gallery.get_by_role("img", name="六视图拼图")
    expect(picture).to_be_visible(timeout=60000)
    assert picture.evaluate("async img => { await img.decode(); return img.naturalWidth > img.naturalHeight; }")
    page.keyboard.press("Escape")
    page.get_by_role("tab", name="操作历史").click()
    page.get_by_role("button", name="撤销", exact=True).click()
    expect(page.locator(".step-count")).to_have_text("步骤 1 / 2")
    page.get_by_role("button", name="多视图", exact=True).click()
    expect(gallery.get_by_label("取景对象").locator("option")).to_have_count(2)
    gallery.get_by_label("取景对象").select_option("fixture")
    gallery.get_by_label("取景部件").select_option("pair")
    restored = gallery.get_by_role("img", name="正视图", exact=True)
    expect(restored).to_be_visible(timeout=60000)
    assert restored.evaluate("async img => { await img.decode(); return img.naturalWidth > 0; }")
    page.keyboard.press("Escape")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chrome")
    args = parser.parse_args()
    with TemporaryDirectory(dir=ROOT / "competition/AI-Geometry-Models/GLTF") as directory:
        path = Path(directory) / "two-solids.glb"
        box = trimesh.creation.box()
        other = trimesh.creation.box(extents=[1, 2, 1])
        other.apply_translation([3, 0, 0])
        scene = trimesh.Scene()
        scene.add_geometry(trimesh.util.concatenate([box, other]), geom_name="pair", node_name="pair")
        scene.export(path)
        with TemporaryDirectory() as database, workbench(Path(database)) as url, sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=args.chrome, headless=True,
                args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
            try:
                verify(browser.new_page(viewport={"width": 1500, "height": 980}), url, path)
            finally:
                browser.close()
    print("Passed: two components, local ASCII slice, isolated part sheet, undo.")
