"""Exercise GLB import, rendering, selection, history, queries and durable reload in Chromium."""

import argparse
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def verify_recursive_focus(page, url, hit):
    endpoint = f"{url.rstrip('/')}/api/tools/call"

    def call(name, args, **envelope):
        response = page.request.post(endpoint, data={"tool": name, "args": args, **envelope})
        result = response.json()
        assert response.ok and result["status"] == "ok", result
        return result

    def assert_nested(outer, inner):
        for axis in range(3):
            assert outer["min"][axis] <= inner["min"][axis] < inner["max"][axis] <= outer["max"][axis]

    def same_world(first, second):
        for key in ("branch", "head", "tip", "world_version", "selection"):
            assert first[key] == second[key], (key, first[key], second[key])

    view = {"branch": "main", "step": 4}
    canvas = page.locator("canvas")
    card = page.locator(".region-card")
    slider = page.get_by_label("选区粒度", exact=True)
    expect(card).to_have_attribute("data-kind", "entity")
    expect(card).to_contain_text("AI 共享选区")
    initial = call("read_region_focus", view)
    assert initial["result"]["focus"]["entity_id"] == "browser-glb-cube"
    display_quality = page.locator(".lod-control input")
    display_quality.fill("3")
    slider.fill(slider.get_attribute("max"))
    assert call("read_region_focus", view)["state"]["revision"] == initial["state"]["revision"]

    def click_region():
        with page.expect_response(lambda reply: reply.url.endswith("/api/documents/default/tools/call") and
                                  reply.request.post_data_json.get("tool") == "set_region_focus") as response:
            canvas.click(position=hit)
        payload = response.value.json()
        assert payload["status"] == "ok", payload
        focus = payload["result"]["focus"]
        expect(card).to_have_attribute("data-depth", str(focus["depth"]))
        expect(card).to_contain_text("AI 共享选区")
        return focus

    coarse = click_region()
    assert coarse["kind"] == "node" and coarse["part_id"] == "A002"
    assert coarse["children"], "second click should cover a group of finer cells"
    fine = click_region()
    assert fine["depth"] > coarse["depth"]
    assert_nested(coarse["world_bounds_m"], fine["world_bounds_m"])
    assert fine["morton"] // (8 ** (fine["depth"] - coarse["depth"])) == coarse["morton"]
    shared = call("read_region_focus", view)
    assert shared["result"]["focus"] == fine
    same_world(initial["state"], shared["state"])

    # Both sliders are local preferences. The committed address remains available to other clients.
    slider.fill(slider.get_attribute("min"))
    display_quality.fill("1")
    after_sliders = call("read_region_focus", view)
    assert after_sliders["result"]["focus"] == fine
    assert after_sliders["state"]["revision"] == shared["state"]["revision"]

    # Fine rendering can select the entire part root. Switching back to coarse
    # rendering must still let the same ray address the original surface leaf.
    display_quality.fill("3")
    broad = click_region()
    assert broad["depth"] == 0 and broad["children"]
    assert_nested(broad["world_bounds_m"], fine["world_bounds_m"])
    slider.fill(slider.get_attribute("max"))
    display_quality.fill("1")
    assert click_region()["morton"] == coarse["morton"]
    assert click_region()["morton"] == fine["morton"]
    page.get_by_role("button", name="返回上一级选区").click()
    expect(card).to_have_attribute("data-depth", str(fine["depth"] - 1))
    expect(card).to_contain_text("AI 共享选区")
    parent = call("read_region_focus", view)
    assert parent["result"]["focus"]["morton"] == fine["morton"] // 8

    # Select the coarser address from another tool client and let the page follow it.
    restored = call("set_region_focus", {**view, "entity_id": coarse["entity_id"],
                    "part_id": coarse["part_id"], "depth": coarse["depth"], "morton": coarse["morton"]},
                    expected_revision=parent["state"]["revision"], branch="main", session_id=shared["state"]["session_id"])
    same_world(initial["state"], restored["state"])
    expect(card).to_have_attribute("data-depth", str(coarse["depth"]))
    expect(card).to_have_attribute("data-morton", str(coarse["morton"]))
    page.reload()
    page.get_by_role("button", name="查看立方格", exact=True).click()
    expect(card).to_have_attribute("data-morton", str(coarse["morton"]))
    print(f"A002 recursive focus: entity -> depth {coarse['depth']} ({coarse['node']['size_m']} m) "
          f"-> depth {fine['depth']} ({fine['node']['size_m']} m), address {fine['morton']}.", flush=True)


def verify_model_import(page, url, shots):
    requests = []
    responses = []
    page_errors = []
    page.on("request", lambda request: requests.append(request.post_data_json)
            if request.url.endswith("/api/documents/default/tools/call") and request.post_data_json else None)
    page.on("response", lambda response: responses.append((response.status, response.request.post_data_json))
            if response.url.endswith("/api/documents/default/tools/call") else None)
    page.on("pageerror", lambda error: page_errors.append(str(error)))
    page.goto(f"{url.rstrip('/')}/project/default/")
    expect(page.locator(".step-count")).to_have_text("步骤 3 / 3")
    page.get_by_label("场景物体 ID").fill("browser-glb-cube")
    page.get_by_role("button", name="导入并加入场景").click()
    try:
        expect(page.locator(".headline-stats")).to_contain_text("28 个物体", timeout=30000)
    except AssertionError:
        print("Import error:", page.locator(".session-error").all_text_contents(), flush=True)
        print("Tool calls:", requests, flush=True)
        print("Tool responses:", responses, flush=True)
        print("Page errors:", page_errors, flush=True)
        raise
    expect(page.locator("canvas")).to_be_visible()
    page.get_by_role("button", name="查看立方格", exact=True).click()
    page.wait_for_function("Number(document.querySelector('canvas').dataset.modelProxyCount) > 0")
    expect(page.locator(".step-count")).to_have_text("步骤 4 / 4")
    canvas = page.locator("canvas")
    box = canvas.bounding_box()
    assert box
    hit = {"x": box["width"] / 2, "y": box["height"] / 2}
    canvas.click(position=hit)
    expect(page.locator(".picked strong")).to_have_text("browser-glb-cube")
    page.locator("canvas").screenshot(path=str(shots / "imported-model.png"))

    state_read = page.request.post(f"{url.rstrip('/')}/api/tools/call", data={
        "tool": "state_read", "args": {"step": 4},
    }).json()
    assert state_read["status"] == "ok", state_read
    world = state_read["result"]["world"]
    entity = next(item for item in world["entities"] if item["id"] == "browser-glb-cube")
    asset_ref = entity["geometry_ref"]
    asset = state_read["result"]["geometry_assets"][asset_ref]
    assert asset["source"]["format"] == "glTF 2.0 binary"
    assert len(asset["parts"]) == 1 and asset["parts"][0]["source_node"] == "A002"
    assert asset["parts"][0]["occupancy_semantics"] == "solid_volume"
    assert len(state_read["result"]["entry"]["changes"]) == 1
    assert state_read["result"]["entry"]["changes"][0]["after"]["geometry_ref"] == asset_ref

    names = [request["tool"] for request in requests]
    assert "import_model" in names and "instantiate_geometry_asset" in names, names
    imported = requests[names.index("import_model")]
    instantiated = requests[names.index("instantiate_geometry_asset")]
    assert imported["args"]["source_path"] == "competition/AI-Geometry-Models/GLTF/AI_Geometry_Input.glb"
    assert imported["args"]["part_ids"] == ["A002"]
    assert instantiated["args"]["asset_ref"] == asset_ref
    assert instantiated["args"]["translation_m"] == [0, 0, 0]
    verify_recursive_focus(page, url, hit)

    # The exact GLB closed cube has occupied voxels. The browser leaves policy
    # unset so the backend chooses its model-aware voxel source policy.
    with page.expect_response(lambda response: response.url.endswith("/api/documents/default/tools/call")
                              and response.request.post_data_json.get("tool") == "query_scene_distance") as pending:
        page.get_by_role("button", name="执行本次查询").click()
    query = pending.value.request.post_data_json
    assert "source_policy" not in query["args"]["query_options"], query
    query_reply = pending.value.json()
    assert query_reply["status"] == "ok", query_reply
    assert query_reply["result"]["source_policy"] == "voxel_only", query_reply
    assert query_reply["result"]["source_volume_classification"] == "solid_for_closed_meshes"
    expect(page.locator(".precision-result strong")).to_have_text("测点位于已知占据格内或格面上")

    # One user edit moves the model instance while sharing its immutable asset.
    page.get_by_label("X 位移（米）").fill("0.5")
    page.get_by_role("button", name="移动选区").click()
    expect(page.locator(".step-count")).to_have_text("步骤 5 / 5")
    moved = page.request.post(f"{url.rstrip('/')}/api/tools/call", data={
        "tool": "state_read", "args": {"step": 5},
    }).json()["result"]["world"]
    moved_entity = next(item for item in moved["entities"] if item["id"] == "browser-glb-cube")
    assert moved_entity["translation_m"] == [0.5, 0, 0]
    assert moved_entity["geometry_ref"] == asset_ref
    # The saved region belongs to step 4. Resolve a fresh target for editing at step 5.
    old_focus = page.request.post(f"{url.rstrip('/')}/api/tools/call", data={
        "tool": "read_region_focus", "args": {"branch": "main", "step": 5},
    }).json()["result"]
    assert old_focus["focus"]["step"] == 4 and not old_focus["matches_snapshot"]
    canvas.click(position=hit)

    pick_action = page.get_by_role("button", name="选中整个物体")
    expect(pick_action).to_be_enabled()
    page.get_by_label("本步进度").fill("50")
    expect(pick_action).to_be_disabled()
    page.get_by_role("button", name="返回当前步骤").click()
    expect(pick_action).to_be_enabled()
    page.locator(".history-row").nth(3).click()
    expect(page.locator(".step-count")).to_have_text("步骤 4 / 5")
    expect(page.locator(".region-card")).to_have_count(0)
    page.get_by_role("button", name="返回当前步骤").click()
    expect(pick_action).to_be_enabled()

    page.get_by_role("button", name="撤销").click()
    expect(page.locator(".step-count")).to_have_text("步骤 4 / 5")
    page.get_by_role("button", name="重做").click()
    expect(page.locator(".step-count")).to_have_text("步骤 5 / 5")
    page.locator(".history-row").nth(2).click()
    expect(page.locator(".step-count")).to_have_text("步骤 3 / 5")
    page.wait_for_function("Number(document.querySelector('canvas').dataset.modelProxyCount) === 0")
    page.get_by_role("button", name="返回当前步骤").click()
    expect(page.locator(".step-count")).to_have_text("步骤 5 / 5")
    page.reload()
    expect(page.locator(".step-count")).to_have_text("步骤 5 / 5")
    page.get_by_role("button", name="查看立方格", exact=True).click()
    page.wait_for_function("Number(document.querySelector('canvas').dataset.modelProxyCount) > 0")

    for step in (3, 4, 5):
        reply = page.request.post(f"{url.rstrip('/')}/api/tools/call", data={
            "tool": "state_read", "args": {"step": step},
        }).json()
        assert reply["status"] == "ok", reply
        if step == 3:
            assert not reply["result"].get("geometry_assets", {})
        else:
            assert asset_ref in reply["result"]["geometry_assets"]
    print("GLB UI import, model voxels, world query, transform, undo/redo, historical read and reload passed.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:4176/")
    parser.add_argument("--chrome")
    args = parser.parse_args()
    shots = Path(tempfile.mkdtemp(prefix="angrid-glb-"))
    print(f"Screenshots: {shots}", flush=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=args.chrome, headless=True,
            args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            try:
                verify_model_import(page, args.url, shots)
            finally:
                page.close()
        finally:
            browser.close()


if __name__ == "__main__":
    main()
