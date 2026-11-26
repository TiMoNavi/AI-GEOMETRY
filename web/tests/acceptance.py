"""M2 browser acceptance. Start the production preview before running this file."""

import argparse
import json
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright


RECORD = Path(__file__).resolve().parents[2] / "examples/m1/three_steps.json"


def button(page, label):
    return page.get_by_role("button", name=label, exact=True)


def check_step(page, index):
    expect(page.locator(".history-row").nth(index)).to_have_attribute("aria-current", "step")
    expect(page.locator(".tool-list button").nth(index)).to_have_attribute("aria-current", "step")
    expect(page.locator(".step-count")).to_have_text(f"步骤 {index + 1} / 3")


def pick_upper_cube(page, moved):
    canvas = page.locator("canvas")
    box = canvas.bounding_box()
    for fy in (.27, .32, .37, .22, .42, .47):
        for fx in (.5, .45, .55):
            canvas.click(position={"x": box["width"] * fx, "y": box["height"] * fy})
            identity = page.locator(".picked strong").all_text_contents()
            if identity and identity[0] in moved:
                return identity[0]
    raise AssertionError("Clicking the upper layer did not produce a recorded moving entity")


def verify_view(page, url, narrow, shots):
    requests, errors = [], []
    page.on("request", lambda request: requests.append(request.url))
    page.on("pageerror", lambda error: errors.append(str(error)))
    # Observe the production Three.js camera through its developer-tools event hook.
    page.add_init_script("""
        window.__THREE_DEVTOOLS__ = new EventTarget();
        window.__THREE_DEVTOOLS__.addEventListener('observe', ({detail}) => {
            if (detail.isScene) detail.onBeforeRender = (_, scene, camera) => {
                window.cameraState = [camera.zoom, ...camera.matrixWorld.elements,
                                      ...camera.projectionMatrix.elements];
            };
        });
    """)
    page.goto(url)
    expect(page.locator("canvas")).to_be_visible()
    expect(page.locator(".headline-stats b").nth(0)).to_have_text("27")
    expect(page.locator(".headline-stats b").nth(1)).to_have_text("9")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    width = "narrow" if narrow else "desktop"
    history = page.locator(".history-row")
    calls = page.locator(".tool-list button")
    selected_steps = page.locator(".step-count")

    def choose(group, index):
        if narrow:
            button(page, "打开操作历史" if group == "history" else "打开调用记录").click()
        (history if group == "history" else calls).nth(index).click()
        check_step(page, index)

    def sequence():
        if narrow:
            button(page, "打开操作历史").click()
        button(page, "从此步连续播放").click()

    archive = json.loads(RECORD.read_text(encoding="utf-8"))
    moves = {c["after"]["id"]: c for c in archive["steps"][2]["changes"]}
    cube_id = pick_upper_cube(page, moves)
    move = moves[cube_id]

    def verify_z(fraction):
        z = move["before"]["translation_m"][2] + fraction * 0.5
        expect(page.locator(".picked strong")).to_have_text(cube_id)
        expect(page.locator(".picked small")).to_contain_text(f", {z:g}) m")

    verify_z(1)
    choose("history", 1)
    verify_z(0)
    choose("calls", 2)
    verify_z(1)
    choose("calls", 1)
    verify_z(0)
    choose("history", 2)
    slider = page.get_by_role("slider", name="本步进度")
    slider.fill("50")
    verify_z(.5)
    assert history.count() == calls.count() == 3
    slider.fill("100")
    verify_z(1)
    page.screenshot(path=str(shots / f"{width}.png"))

    # Check the rendered picture responds to gestures and the actual camera survives navigation.
    canvas = page.locator("canvas")
    def rendered():
        page.mouse.move(0, 0)
        page.evaluate("new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
        return canvas.screenshot()

    initial = rendered()
    initial_camera = page.evaluate("window.cameraState")
    assert initial_camera
    box = canvas.bounding_box()
    x = box["x"] + box["width"] * .4
    y = box["y"] + box["height"] * .64
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + 41, y - 13, steps=4)
    page.mouse.up()
    button(page, "放大").click()
    rotated = rendered()
    assert rotated != initial, "camera controls did not change the picture"
    rotated_camera = page.evaluate("window.cameraState")
    assert rotated_camera != initial_camera
    verify_z(1)
    choose("history", 1)
    choose("history", 2)
    rendered()
    assert page.evaluate("window.cameraState") == rotated_camera, "changing history reset the camera"
    button(page, "复位视角").click()
    button(page, "从头重播本步").click()
    button(page, "暂停播放").click()
    paused = int(slider.input_value())
    assert paused < 100
    page.wait_for_timeout(180)
    assert int(slider.input_value()) == paused
    button(page, "播放本步").click()
    expect(slider).to_have_value("100", timeout=5500)
    verify_z(1)

    choose("history", 0)
    sequence()
    expect(selected_steps).to_have_text("步骤 2 / 3")
    expect(selected_steps).to_have_text("步骤 3 / 3")
    expect(slider).to_have_value("100")
    verify_z(1)
    choose("history", 0)
    sequence()
    choose("history", 1)
    page.wait_for_timeout(900)
    check_step(page, 1)
    verify_z(0)
    assert history.count() == 3
    assert not errors, errors
    assert all(urlsplit(r).netloc == urlsplit(url).netloc for r in requests), requests
    print(f"{width}: {cube_id} at z=0.5/0.75/1.0 m; orbit, selection, scrub, pause, "
          f"sequence and interruption passed. {len(requests)} local requests.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:4175/")
    parser.add_argument("--chrome", help="Optional Chromium executable (otherwise Playwright Chromium)")
    args = parser.parse_args()
    shots = Path(tempfile.mkdtemp(prefix="angrid-m2-"))
    print(f"Screenshots: {shots}", flush=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=args.chrome, headless=True,
                    args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        try:
            for width, height in ((1440, 900), (390, 844)):
                page = browser.new_page(viewport={"width": width, "height": height})
                try:
                    verify_view(page, args.url, width == 390, shots)
                finally:
                    page.close()
        finally:
            browser.close()


if __name__ == "__main__":
    main()
