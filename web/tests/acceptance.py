"""M2 browser acceptance. Start the production preview before running this file."""

import argparse
import json
import tempfile
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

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
    requests, errors, api_requests = [], [], []
    def observe_request(request):
        requests.append(request.url)
        if request.url.endswith("/api/documents/default/tools/call"):
            api_requests.append(request.post_data_json)
    page.on("request", observe_request)
    page.on("pageerror", lambda error: errors.append(str(error)))
    # Observe the production Three.js camera through its developer-tools event hook.
    page.add_init_script("""
        window.__THREE_DEVTOOLS__ = new EventTarget();
        window.__THREE_DEVTOOLS__.addEventListener('observe', ({detail}) => {
            if (detail.isScene) detail.onBeforeRender = (_, scene, camera) => {
                window.cameraState = [camera.zoom, ...camera.matrixWorld.elements,
                                      ...camera.projectionMatrix.elements];
                window.projectWorld = xyz => camera.position.clone().fromArray(xyz).project(camera).toArray();
            };
        });
    """)
    page.goto(f"{url.rstrip('/')}/project/default/")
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
        button(page, "从当前步骤开始回放").click()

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
    previous_camera = page.evaluate("window.cameraState")
    button(page, "多视图").click()
    gallery = page.get_by_role("dialog", name="多视角图像")
    expect(gallery).to_contain_text("第 2 步的终态 · 世界 v1")
    panels = gallery.locator("figure img")
    expect(panels).to_have_count(4)
    assert panels.evaluate_all("""images => Promise.all(images.map(async image => {
        await image.decode(); return image.naturalWidth === 512 && image.naturalHeight === 512;
    })).then(values => values.every(Boolean))""")
    page.keyboard.press("Escape")
    expect(gallery).to_have_count(0)
    check_step(page, 1)
    assert page.evaluate("window.cameraState") == previous_camera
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

    def scene_pixels():
        overlays = page.locator(".lod-control, .picked, .scene-tools")
        visibility = overlays.evaluate_all("items => items.map(item => item.style.visibility)")
        overlays.evaluate_all("items => items.forEach(item => item.style.visibility = 'hidden')")
        try:
            return canvas.screenshot()
        finally:
            overlays.evaluate_all("(items, old) => items.forEach((item, i) => item.style.visibility = old[i])",
                                  visibility)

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
    expect(button(page, "播放本步")).to_be_visible()
    page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
    paused = int(slider.input_value())
    assert paused < 100
    page.wait_for_timeout(180)
    assert int(slider.input_value()) == paused
    button(page, "播放本步").click()
    expect(slider).to_have_value("100", timeout=5500)
    verify_z(1)

    choose("history", 0)
    page.evaluate("""() => {
      const count = document.querySelector('.step-count');
      window.playedSteps = [];
      const observer = new MutationObserver(() => {
        window.playedSteps.push(count.textContent);
        if (count.textContent === '步骤 3 / 3') observer.disconnect();
      });
      observer.observe(count, {subtree: true, childList: true, characterData: true});
    }""")
    sequence()
    expect(selected_steps).to_have_text("步骤 3 / 3")
    assert "步骤 2 / 3" in page.evaluate("window.playedSteps")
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

    # Coarse display merges only complete, uniformly selected voxel blocks.
    # Changing the view level must not create a geometry or session edit.
    owner_id = next(call["owner_id"] for call in api_requests if call.get("owner_id"))

    def read_state():
        return page.evaluate("""async owner_id => {
          const response = await fetch('/api/tools/call', {method:'POST',
            headers:{'Content-Type':'application/json'},
            body:JSON.stringify({tool:'history_read',args:{limit:0},owner_id})});
          const reply = await response.json();
          if (!response.ok || reply.status !== 'ok') throw new Error(JSON.stringify(reply));
          return reply.state;
        }""", owner_id)

    before_lod = read_state()
    reads = {"history_read", "state_read", "capture_view", "resolve_region", "read_region_focus"}
    writes_start = len(api_requests)
    detail_slider = page.locator(".lod-control input")
    detail_slider.fill("1")
    for _ in range(5):
        page.locator(".scene-tools button").nth(1).click()
    distant_coarse = scene_pixels()
    coarse_lod = canvas.evaluate("(canvas) => ({count: canvas.dataset.displayProxyCount, level: canvas.dataset.displayLevel, pixels: canvas.dataset.screenCellPixels})")
    detail_slider.fill("3")
    rendered()
    distant_fine = scene_pixels()
    fine_lod = canvas.evaluate("(canvas) => ({count: canvas.dataset.displayProxyCount, level: canvas.dataset.displayLevel, pixels: canvas.dataset.screenCellPixels})")
    assert int(coarse_lod["count"]) < int(fine_lod["count"]), (coarse_lod, fine_lod)
    assert distant_coarse != distant_fine, (coarse_lod, fine_lod, "display detail changed proxy count but not visible pixels")
    assert read_state()["revision"] == before_lod["revision"]
    assert all(call["tool"] in reads for call in api_requests[writes_start:])

    # A click on the merged display proxy must still resolve to an original entity ID.
    detail_slider.fill("1")
    rendered()
    box = canvas.bounding_box()
    x, y, _ = page.evaluate("window.projectWorld([0.125, 0, 0.125])")
    canvas.click(position={"x": (x + 1) * box["width"] / 2, "y": (1 - y) * box["height"] / 2})
    expect(page.locator(".picked strong")).to_have_text("cube-0-0-0")
    entity_id = page.locator(".picked strong").inner_text()
    generated_ids = {change["after"]["id"] for change in archive["steps"][0]["changes"]}
    assert entity_id in generated_ids, entity_id
    after_pick = read_state()
    assert all(call["tool"] in reads | {"set_region_focus"} for call in api_requests[writes_start:])
    writes_start = len(api_requests)

    # At close zoom each original cell is large enough that quality tiers converge.
    page.locator(".scene-tools button").nth(2).click()
    for _ in range(8):
        page.locator(".scene-tools button").nth(0).click()
    detail_slider.fill("1")
    page.wait_for_timeout(180)
    rendered()
    normal_coarse = scene_pixels()
    detail_slider.fill("3")
    page.wait_for_timeout(180)
    rendered()
    normal_fine = scene_pixels()
    if normal_coarse != normal_fine:
        zoom, projection_y = page.evaluate("() => [window.cameraState[0], window.cameraState[22]]")
        cell_pixels = (archive["initial_world"]["cell_size_m"] * projection_y *
                       page.locator("canvas").evaluate("(canvas) => canvas.clientHeight") / 2)
        raise AssertionError(f"close view kept coarse display proxies or GPU pixels drifted at "
                             f"zoom {zoom}, cell CSS px {cell_pixels}")

    after_lod = read_state()
    for field in ("session_id", "branch", "head", "tip", "world_version", "selection"):
        assert after_lod[field] == before_lod[field], (field, before_lod[field], after_lod[field])
    assert after_lod["revision"] == after_pick["revision"]
    assert all(call["tool"] in reads for call in api_requests[writes_start:]), "rendering detail called a writing tool"
    print(f"{width}: {float(coarse_lod['pixels']):.1f}px roots, {coarse_lod['count']} coarse and "
          f"{fine_lod['count']} fine visible proxies, close zoom restores voxel detail, "
          f"and canvas picking resolves {entity_id} without editing geometry.")
    assert all(r.startswith("data:image/png;base64,") or urlsplit(r).netloc == urlsplit(url).netloc
               for r in requests), [r[:80] for r in requests]
    print(f"{width}: {cube_id} at z=0.5/0.75/1.0 m; orbit, selection, scrub, pause, "
          f"sequence and interruption passed. {len(requests)} local requests.")


def click_with_lost_response(page, control, tool, before, expected_position):
    """Let the backend finish the first call, then drop its response before Chrome sees it."""
    attempts = []

    def lose_first_response(route):
        if route.request.post_data_json["tool"] == tool:
            attempts.append(route.request.post_data_buffer)
            if len(attempts) == 1:
                executed = route.fetch()
                assert executed.ok and executed.json()["status"] == "ok"
                route.abort("connectionreset")
                return
        route.continue_()

    endpoint = "**/api/documents/default/tools/call"
    page.route(endpoint, lose_first_response)
    try:
        control.click()
        expect(page.locator(".step-count")).to_have_text(expected_position)
    finally:
        page.unroute(endpoint, lose_first_response)
    assert len(attempts) == 2 and attempts[0] == attempts[1], attempts
    request = json.loads(attempts[0])
    assert UUID(request["call_id"]).version == 4 and request["tool_version"] == 1
    assert request["session_id"] == before["session_id"]
    assert request["branch"] == before["branch"] and request["expected_revision"] == before["revision"]
    expect(page.get_by_role("alert")).to_have_count(0)
    return request


def verify_session_replacement(page, before):
    # Model a service restart with identical branch, revision and archive.
    # Writes still reach the real service, which checks the session bound to the gesture.
    endpoint = "**/api/documents/default/tools/call"
    position = page.locator(".step-count")
    viewed_id = "replaced-session-for-test"
    writes = []

    def replaced_session(route):
        payload = route.request.post_data_json
        if payload["tool"] in ("history_read", "state_read"):
            assert "call_id" not in payload
            if "session_id" in payload:
                payload["session_id"] = before["session_id"]
            reply = route.fetch(post_data=json.dumps(payload)).json()
            assert reply["state"]["revision"] == before["revision"]
            reply["state"]["session_id"] = viewed_id
            route.fulfill(json=reply)
        else:
            writes.append(payload["session_id"])
            route.continue_()

    page.locator(".history-row").first.click()
    expect(position).to_have_text("步骤 1 / 3")
    page.route(endpoint, replaced_session)
    try:
        expect(position).to_have_text("步骤 3 / 3")
        button(page, "撤销").click()
        expect(page.get_by_role("alert")).to_contain_text("工作会话已更换")
        assert writes == [viewed_id]
        page.locator(".history-row").first.click()
        expect(position).to_have_text("步骤 1 / 3")
    finally:
        page.unroute(endpoint, replaced_session)
    expect(position).to_have_text("步骤 3 / 3")


def verify_shared_history(page, url):
    """Exercise a fresh disposable demo session using both the UI and an HTTP tool client."""
    def invoke(tool, args=None, state=None):
        payload = {"tool": tool, "args": args or {}}
        if state is not None:
            payload["expected_revision"] = state["revision"]
        response = page.request.post(f"{url.rstrip('/')}/api/tools/call", data=payload)
        assert response.ok, response.text()
        reply = response.json()
        assert reply["status"] == "ok", reply
        return reply

    page.goto(f"{url.rstrip('/')}/project/default/")
    position = page.locator(".step-count")
    selected = page.locator(".headline-stats b").nth(1)
    undo = button(page, "撤销")
    redo = button(page, "重做")
    expect(position).to_have_text("步骤 3 / 3")
    expect(redo).to_be_disabled()
    before = invoke("history_read")["state"]
    verify_session_replacement(page, before)
    assert invoke("history_read")["state"] == before
    undo_request = click_with_lost_response(page, undo, "history_undo", before, "步骤 2 / 3")
    state = invoke("history_read")["state"]
    assert state["revision"] == before["revision"] + 1 and state["head"] == before["head"] - 1
    assert state["head"] == 2 and len(state["selection"]) == 9
    # Browse a separate step while another client redoes the move.
    page.locator(".history-row").first.click()
    invoke("history_redo", state=state)
    expect(page.locator(".file")).to_contain_text("执行位置 · 第 3 步")
    expect(position).to_have_text("步骤 1 / 3")
    expect(selected).to_have_text("0")
    button(page, "返回当前步骤").click()
    expect(position).to_have_text("步骤 3 / 3")
    for step in (2, 1, 0):
        undo.click()
        expect(position).to_have_text(f"步骤 {step} / 3")
    expect(undo).to_be_disabled()
    expect(page.locator(".headline-stats b").first).to_have_text("0")
    button(page, "生成 3×3×3 方块堆").click()
    expect(position).to_have_text("步骤 1 / 1")
    expect(page.locator(".headline-stats b").first).to_have_text("27")
    button(page, "选中顶层").click()
    expect(position).to_have_text("步骤 2 / 2")
    expect(selected).to_have_text("9")
    selector = page.get_by_role("combobox", name="切换分支")
    selector.select_option(before["branch"])
    expect(position).to_have_text("步骤 0 / 3")
    for step in (1, 2):
        redo.click()
        expect(position).to_have_text(f"步骤 {step} / 3")
    base = invoke("history_read")["state"]
    page.get_by_role("spinbutton", name="X 位移（米）").fill("0.25")
    move_request = click_with_lost_response(page, button(page, "移动选区"), "translate", base, "步骤 3 / 3")
    assert move_request["call_id"] != undo_request["call_id"] and move_request["source_message"]
    right = invoke("history_read")["state"]
    assert right["head"] == right["tip"] == 3 and right["revision"] == base["revision"] + 1
    assert right["world_version"] == base["world_version"] + 1
    assert len(right["branches"]) == len(base["branches"]) + 1
    fork = right["branch"]
    assert fork != base["branch"]
    expect(selector).to_have_value(fork)
    expect(position).to_have_text("步骤 3 / 3")
    selector.select_option(base["branch"])
    expect(position).to_have_text("步骤 2 / 3")
    redo.click()
    expect(position).to_have_text("步骤 3 / 3")
    for branch, delta in ((fork, [.25, 0, 0]), (base["branch"], [0, 0, .5])):
        move = invoke("history_read", {"branch": branch, "step": 3})["result"]["step"]
        assert move["args"]["delta"] == delta and move["hit_ids"] == base["selection"]
        for change in move["changes"]:
            prev, after = change["before"]["translation_m"], change["after"]["translation_m"]
            assert after == [x + dx for x, dx in zip(prev, delta)]

    # A rejected edit is recorded at the tip and also advances the revision.
    # Exercise this protocol edge case by sending an obsolete selection to the live service.
    rejected = []

    def send_missing_target(route):
        payload = route.request.post_data_json
        if payload["tool"] == "translate":
            payload["args"]["ids"] = ["missing-cube"]
            rejected.append(payload["call_id"])
            route.continue_(post_data=json.dumps(payload))
        else:
            route.continue_()

    endpoint = "**/api/documents/default/tools/call"
    page.route(endpoint, send_missing_target)
    try:
        page.get_by_role("spinbutton", name="X 位移（米）").fill("0.25")
        button(page, "移动选区").click()
        expect(page.get_by_role("alert")).to_contain_text("unknown entity IDs")
        expect(position).to_have_text("步骤 4 / 4")
        assert len(rejected) == 1
    finally:
        page.unroute(endpoint, send_missing_target)
    print("Same-revision session replacement cleared old preview and rejected the stale write. "
          "Lost-response undo and translate each advanced once. UI and HTTP shared generation, selection, "
          "undo, redo, independent preview and both branch results. Rejected edits did not retry.")

    # Extend the current branch beyond two pages, then navigate across a page boundary.
    state = invoke("history_read")["state"]
    for _ in range(40):
        state = invoke("select_top", state=state)["state"]
    calls = []
    def record_call(request):
        if request.url.endswith("/api/documents/default/tools/call"):
            calls.append(request.post_data_json)

    page.on("request", record_call)
    page.reload()
    rows = page.locator(".history-row")
    expect(position).to_have_text("步骤 44 / 44")
    expect(rows).to_have_count(4)
    assert [call["args"]["step"] for call in calls if call["tool"] == "state_read"] == [44]
    button(page, "较早一页").click()
    expect(rows.first.locator(".step-marker")).to_have_text("21")
    expect(rows).to_have_count(20)
    button(page, "较早一页").click()
    expect(rows.first.locator(".step-marker")).to_have_text("01")
    rows.last.click()
    expect(position).to_have_text("步骤 20 / 44")
    button(page, "下一步").click()
    expect(position).to_have_text("步骤 21 / 44")
    expect(rows.first.locator(".step-marker")).to_have_text("21")
    invoke("history_switch", {"branch": fork}, state)
    expect(selector).to_have_value(fork)
    expect(position).to_have_text("步骤 21 / 44")
    expect(page.locator(".player-status")).to_contain_text(base["branch"])
    button(page, "返回当前步骤").click()
    expect(position).to_have_text("步骤 3 / 3")
    assert [call["args"]["step"] for call in calls if call["tool"] == "state_read"] == [44, 20, 21, 3]
    assert all("include_record" not in call["args"] for call in calls)
    assert all(0 <= call["args"]["limit"] <= 20 for call in calls if call["tool"] == "history_read")
    print("44 steps: summary pages held at most 20 rows. State reads covered only 44, 20, 21, "
          "and the new branch head. An external branch switch preserved the pinned view.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:4175/")
    parser.add_argument("--chrome", help="Optional Chromium executable (otherwise Playwright Chromium)")
    parser.add_argument("--edit-test-session", action="store_true",
                        help="Exercise undo, redo and branching on a freshly started demo service")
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
            if args.edit_test_session:
                page = browser.new_page(viewport={"width": 1440, "height": 900})
                try:
                    verify_shared_history(page, args.url)
                finally:
                    page.close()
        finally:
            browser.close()


if __name__ == "__main__":
    main()
