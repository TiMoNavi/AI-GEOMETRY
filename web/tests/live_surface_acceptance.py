"""After npm run build, compare rendered pixels while MCP edits an open, disposable project."""

import argparse
from io import BytesIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from urllib.parse import urlparse

import numpy as np
from PIL import Image
from playwright.sync_api import expect, sync_playwright
from scipy.ndimage import distance_transform_edt

from native_geometry_acceptance import workbench
from experiments.contest.contest_door_sweep import measure
from experiments.replay.contest_mesh_edits import SOURCE, call, export_part, top_seed
from experiments.workbench.workbench_mcp_client import open_project


def canvas_image(page, output, name):
    canvas = page.locator(".center canvas")
    expect(canvas).to_be_visible(timeout=25000)
    # Allow the Three.js resize observer and the first draw to complete.
    page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
    data = canvas.screenshot()
    if output:
        (output / (name + ".png")).write_bytes(data)
    return np.asarray(Image.open(BytesIO(data)).convert("RGB"), dtype=np.int16)


def changed_pixels(before, after):
    assert before.shape == after.shape, (before.shape, after.shape)
    return int(np.count_nonzero(np.max(np.abs(before - after), axis=2) > 18))


def wait_for_mesh(page, triangles):
    # Check the count supplied by the decoded model and the actual WebGL canvas.
    expect(page.locator(".source-caption")).to_contain_text(f"{triangles:,} 个三角面", timeout=30000)
    expect(page.locator(".center canvas")).to_be_visible(timeout=20000)


def verify_detail_drag(page):
    slider = page.get_by_role("slider", name="渲染细节")
    slider.fill("0")
    status = page.locator(".lod-control [role=status]")
    settled = re.compile("按源曲面显示|预算内局部细化")
    expect(status).to_have_text(settled, timeout=60000)
    page.wait_for_function("() => Number(document.querySelector('.center canvas').dataset.surfaceCellCount) > 0")
    track = slider.bounding_box()
    x, y = track["x"], track["y"] + track["height"] / 2
    # Sample the painted frame throughout, including the render turns between mouse events.
    slider.evaluate("""input => {
      const frames = window.__detailFrames = [];
      function record() {
        const canvas = document.querySelector('.center canvas');
        const r = input.getBoundingClientRect();
        frames.push({x: r.x, y: r.y, w: r.width, h: r.height, value: +input.value,
          cells: Number(canvas?.dataset.surfaceCellCount || 0),
          holding: document.querySelector('.lod-control [role=status]')?.textContent.includes('保持上一档')});
        window.__detailRaf = requestAnimationFrame(record);
      }
      record();
    }""")
    start = x + 5
    end = x + track["width"] - 5
    page.mouse.move(start, y)
    page.mouse.down()
    try:
        page.mouse.move(end, y, steps=4)
        expect(slider).to_have_value("6")
        page.wait_for_function("() => window.__detailFrames.some(f => f.value === 6 && f.holding)", timeout=15000)
        page.mouse.move(start + (end - start) / 3, y, steps=3)
    finally:
        page.mouse.up()
    expect(slider).to_have_value("2")
    expect(status).to_have_text(settled, timeout=60000)
    frames = page.evaluate("""() => {
      cancelAnimationFrame(window.__detailRaf);
      return window.__detailFrames;
    }""")
    assert all(f["cells"] > 0 for f in frames), "A surface frame disappeared while computing new detail"
    drift = max(max(f[k] for f in frames) - min(f[k] for f in frames) for k in ("x", "y", "w", "h"))
    assert drift <= 1, f"Detail slider track moved {drift} CSS pixels during the drag"
    assert {0, 6, 2}.issubset({f["value"] for f in frames}), frames
    assert any(f["holding"] for f in frames)
    print(f"Detail drag 0 → 6 → 2 kept {len(frames)} surface frames; track movement {drift:.2f}px.")


def run(browser, url, output):
    with browser.new_context(viewport={"width": 1450, "height": 920}) as context:
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(url)
        row = page.locator('.library-files li[data-document-id="default"] a').first
        row.click()
        page.wait_for_url("**/project/default/")
        assert not urlparse(page.url).query
        expect(page.locator(".step-count")).to_have_text("步骤 0 / 0")
        page.mouse.move(1, 1)
        # history.replaceState can produce Playwright's framenavigated signal
        # on a live document. A window-local marker is lost on an actual reload.
        document_marker = page.evaluate("window.__viewportTestMarker = crypto.randomUUID()")
        export_steps = []

        def exported(response):
            if response.url.endswith("/tools/call") and response.request.method == "POST":
                payload = response.request.post_data_json
                if payload.get("tool") == "model-export-geometry" and payload["args"].get("surface") == "source":
                    export_steps.append((payload["args"].get("branch"), payload["args"].get("step")))

        page.on("response", exported)
        with open_project(url, "default", "acceptance-visible-edit", tool_profile="full") as project:
            asset = call(project, "import_model", source_path=SOURCE, part_ids=["A001", "A002"], voxel_size_m=.25)
            call(project, "instantiate_geometry_asset", base_version=0, entity_id="assembly",
                 asset_ref=asset["asset_ref"], translation_m=[0, 0, 0])
            # Detach the cube before taking the reference image so entity selection
            # and part identities are already identical across both captures.
            call(project, "geometry-extract-part", base_version=project.world["version"],
                 entity_id="assembly", part_id="A002", new_entity_id="cube")
            expect(page.locator(".step-count")).to_have_text("步骤 2 / 2", timeout=30000)
            wait_for_mesh(page, 16140)
            original = canvas_image(page, output, "cube-before")
            part = dict(entity_id="cube", part_id="A002")
            bounds = call(project, "query_entity_bounds", **part)["source_geometry_bounds_local_m"]
            seed = top_seed(project, part, bounds)
            selection = call(project, "geometry-inspect-planar-patch", **part, seed_face_id=seed)
            call(project, "geometry-offset-planar-patch", base_version=project.world["version"], **part,
                 asset_ref=selection["asset_ref"], seed_face_id=seed, offset_m=.5)
            edited = export_part(project, **part)
            np.testing.assert_allclose(edited.extents, [2.5, 2.5, 3.0])
            expect(page.locator(".step-count")).to_have_text("步骤 3 / 3", timeout=30000)
            wait_for_mesh(page, 16140)
            raised = canvas_image(page, output, "cube-raised")
            difference = changed_pixels(original, raised)
            assert difference > 500, f"Raised cube changed only {difference} rendered pixels"
            assert ("main", 3) in export_steps, export_steps

            page.locator(".history-row").nth(1).click()
            expect(page.locator(".step-count")).to_have_text("步骤 2 / 3")
            wait_for_mesh(page, 16140)
            call(project, "geometry-split-part", base_version=project.world["version"], entity_id="assembly",
                 part_id="A001", plane_point_m=[0, 0, .5], plane_normal=[0, 0, 1], keep_side="positive")
            expect(page.locator(".step-count")).to_have_text("步骤 2 / 4", timeout=30000)
            wait_for_mesh(page, 16140)
            pinned = canvas_image(page, output, "pinned-original")
            assert changed_pixels(original, pinned) < 100, "External edit replaced the pinned frame"
            assert ("main", 4) not in export_steps, export_steps

            page.get_by_role("button", name=re.compile("返回执行位置")).click()
            expect(page.locator(".step-count")).to_have_text("步骤 4 / 4", timeout=30000)
            wait_for_mesh(page, 11274)
            cut = canvas_image(page, output, "cube-and-cut-sphere")
            assert ("main", 4) in export_steps, export_steps
            assert changed_pixels(cut, raised) > 500
            page.get_by_role("button", name="查看立方格", exact=True).click()
            expect(page.locator(".lod-control")).to_be_visible(timeout=15000)
            verify_detail_drag(page)
            grid = canvas_image(page, output, "octree")
            # The octree detail toolbar takes a few extra pixels of height.
            height, width = np.minimum(cut.shape[:2], grid.shape[:2])
            assert changed_pixels(cut[:height, :width], grid[:height, :width]) > 500
            page.get_by_role("button", name="查看源曲面", exact=True).click()
            wait_for_mesh(page, 11274)
            assert page.evaluate("window.__viewportTestMarker") == document_marker, "The page reloaded"
            assert not errors, errors
            print(f"External top-face edit changed {difference} canvas pixels. "
                  f"Historical scene survived a second write. Browser snapshots: {export_steps}.")


def verify_rotation(browser, url, output):
    # At physical contact, both solids project onto the same screen point.
    # Allow a few pixels for antialiasing and their drawn outlines.
    with browser.new_context(viewport={"width": 1450, "height": 920}) as context:
        page = context.new_page()
        page.goto(url)
        project_id = page.request.post(url + "/api/documents", data={"name": "门轴图形验收"}).json()["document"]["id"]
        page.reload()
        page.locator(f'.library-files li[data-document-id="{project_id}"] a').first.click()
        expect(page.locator(".step-count")).to_have_text("步骤 0 / 0")
        document_marker = page.evaluate("window.__viewportTestMarker = crypto.randomUUID()")
        with open_project(url, project_id, "acceptance-visible-rotation", tool_profile="full") as project:
            measured = measure(project, True)
        panel = page.locator(".rotation-panel")
        expect(panel.locator("output")).to_have_text("20.9°", timeout=30000)
        expect(panel.locator("strong")).to_have_text("接触")
        assert round(measured["sweep"]["first_contact_deg"], 1) == 20.9
        def screen_gap(name):
            image = canvas_image(page, output, name)
            red, green, blue = image.transpose(2, 0, 1)
            door = (green > red + 24) & (green > blue + 6)
            chair = (red > green + 24) & (green > blue + 14)
            assert door.sum() > 200 and chair.sum() > 150
            gap = float(distance_transform_edt(~door)[chair].min())
            assert gap < 5, f"{name}: door/chair masks are {gap:.2f} pixels apart"
            return gap
        touch_gap = screen_gap("first-contact")
        page.locator("#rotation-angle").evaluate("""slider => {
          Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(slider, "45");
          slider.dispatchEvent(new Event("input", {bubbles: true}));
        }""")
        expect(panel.locator("strong")).to_have_text("实体重叠")
        overlap_gap = screen_gap("overlap-45")
        assert page.evaluate("window.__viewportTestMarker") == document_marker
        print(f"Rendered door/chair silhouette gaps: {touch_gap:.2f}px at first contact, "
              f"{overlap_gap:.2f}px at 45 degrees.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chrome", help="path to an installed Chromium binary")
    parser.add_argument("--output", type=Path, help="save canvas screenshots")
    args = parser.parse_args()
    if args.output:
        args.output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as temp, workbench(Path(temp), preview=True) as url, sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=args.chrome, headless=True,
                                              args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        try:
            run(browser, url, args.output)
            verify_rotation(browser, url, args.output)
        finally:
            browser.close()
