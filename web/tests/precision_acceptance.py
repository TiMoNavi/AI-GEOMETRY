"""Verify query tolerance and render detail independently on the three-step demonstration."""

import argparse

from playwright.sync_api import expect, sync_playwright


def verify_precision(page, url):
    seen = []
    page.on("request", lambda request: seen.append(request.post_data_json)
            if request.url.endswith("/api/documents/default/tools/call") else None)
    page.goto(f"{url.rstrip('/')}/project/default/")
    expect(page.locator(".step-count")).to_have_text("步骤 3 / 3")

    def call(tool, args):
        response = page.request.post(f"{url.rstrip('/')}/api/tools/call", data={"tool": tool, "args": args})
        assert response.ok, response.text()
        reply = response.json()
        assert reply["status"] == "ok", reply
        return reply

    archive = call("history_read", {"branch": "main", "include_record": True})
    before = call("state_read", {"branch": "main", "step": 2})
    page.locator(".history-row").nth(1).click()
    expect(page.locator(".step-count")).to_have_text("步骤 2 / 3")
    canvas = page.locator("canvas")
    quality = page.locator(".lod-control input")
    quality.fill("1")
    for _ in range(5):
        page.get_by_role("button", name="缩小", exact=True).click()
    page.wait_for_function("Number(document.querySelector('canvas').dataset.displayProxyCount) < 27")
    panel = page.get_by_role("region", name="本次查询精度")
    panel.get_by_label("查询目标方块").select_option("cube-0-0-2")
    probe = [0.125, 0.125, 0.625]
    for axis, coord in zip("XYZ", probe):
        panel.get_by_label(f"测点 {axis}（米）").fill(str(coord))

    def lod():
        return canvas.evaluate("""c => [c.dataset.displayProxyCount, c.dataset.displayLevel,
                                        c.dataset.screenCellPixels]""")

    def measure(epsilon_mm, budget):
        panel.get_by_label("本次计算容差（毫米）").fill(str(epsilon_mm))
        panel.get_by_label("本次计算节点预算").fill(str(budget))
        with page.expect_response(lambda r: r.url.endswith("/api/documents/default/tools/call")
                                  and r.request.post_data_json["tool"] == "query_cube_clearance") as pending:
            panel.get_by_role("button", name="执行本次查询").click()
        response = pending.value
        payload = response.request.post_data_json
        options = {"epsilon_m": epsilon_mm / 1000, "max_cells": budget, "source_policy": "exact_v1_cube"}
        assert payload["args"] == {"branch": "main", "step": 2, "point_m": probe,
                                   "entity_id": "cube-0-0-2", "query_options": options}, payload
        assert payload["session_id"] == before["state"]["session_id"] and payload["branch"] == "main"
        body = response.json()
        assert body["state"] == before["state"] and body["status"] == "ok", body
        result = body["result"]
        assert (result["branch"], result["step"], result["world_version"]) == ("main", 2, 1)
        assert result["verdict"] == "inside" and result["interval_m"] == [-.125, -.125], result
        assert result["query_options"] == options and result["visited_nodes"] == 1
        expect(panel.get_by_role("status")).to_contain_text("测点在方块内部")
        return result

    coarse = lod()
    measure(1, 1)
    tight = measure(.1, 17)
    assert lod() == coarse and quality.input_value() == "1"
    quality.fill("3")
    page.wait_for_function("n => Number(document.querySelector('canvas').dataset.displayProxyCount) > n",
                           arg=int(coarse[0]))
    assert measure(.1, 17) == tight
    assert call("state_read", {"branch": "main", "step": 2}) == before
    assert call("history_read", {"branch": "main", "include_record": True}) == archive

    # The whole-world query reads the same historical snapshot and has its own
    # refinement budget, independent of render quality and the active cursor.
    page.locator(".history-row").nth(2).click()
    expect(page.locator(".step-count")).to_have_text("步骤 3 / 3")
    panel = page.get_by_role("region", name="本次查询精度")
    panel.get_by_label("查询目标方块").select_option("")
    probe = [0.125, 0.125, 0.875]
    for axis, coord in zip("XYZ", probe):
        panel.get_by_label(f"测点 {axis}（米）").fill(str(coord))

    before_scene = call("state_read", {"branch": "main", "step": 3})
    quality.fill("1")
    page.wait_for_function("Number(document.querySelector('canvas').dataset.displayProxyCount) < 27")
    scene_lod = lod()

    def measure_scene(budget):
        panel.get_by_label("本次计算容差（毫米）").fill("0.01")
        panel.get_by_label("本次计算节点预算").fill(str(budget))
        with page.expect_response(lambda r: r.url.endswith("/api/documents/default/tools/call")
                                  and r.request.post_data_json["tool"] == "query_scene_distance") as pending:
            panel.get_by_role("button", name="执行本次查询").click()
        response = pending.value
        payload = response.request.post_data_json
        assert payload["args"] == {"branch": "main", "step": 3, "point_m": probe,
            "query_options": {"epsilon_m": 0.00001, "max_cells": budget, "source_policy": "exact_v1_cube"}}
        assert "entity_id" not in payload["args"]
        assert payload["session_id"] == before_scene["state"]["session_id"]
        body = response.json()
        assert body["status"] == "ok" and body["state"] == before_scene["state"], body
        result = body["result"]
        assert result["metric"] == "point_to_solid_union_distance"
        assert (result["branch"], result["step"], result["world_version"]) == ("main", 3, 2)
        assert result["query_options"] == {
            "epsilon_m": 0.00001, "max_cells": budget, "source_policy": "exact_v1_cube"}
        assert result["source_policy"] == "exact_v1_cube"
        return result

    assert lod() == scene_lod
    low_budget = measure_scene(1)
    assert lod() == scene_lod
    assert low_budget["visited_nodes"] == 1
    assert low_budget["stop_reason"] == "node_budget_reached"
    fine = measure_scene(2048)
    assert lod() == scene_lod
    assert fine["met_tolerance"] and fine["stop_reason"] == "exact_geometry", fine
    assert fine["verdict"] == "outside" and fine["interval_m"] == [.125, .125], fine
    assert low_budget["interval_m"][0] <= .125 <= low_budget["interval_m"][1], low_budget
    assert low_budget["interval_width_m"] > fine["interval_width_m"], (low_budget, fine)
    quality.fill("3")
    page.wait_for_function("n => Number(document.querySelector('canvas').dataset.displayProxyCount) > n",
                           arg=int(scene_lod[0]))
    assert measure_scene(2048) == fine
    assert page.get_by_label("查询目标方块").input_value() == ""
    after_scene = call("history_read", {"branch": "main", "limit": 0})
    assert after_scene["state"] == before_scene["state"] == before["state"]
    assert quality.input_value() == "3"
    assert {request["tool"] for request in seen} <= {
        "state_read", "history_read", "query_cube_clearance", "query_scene_distance"}
    print(f"Step 2 cube query and step 3 whole-scene distance used independent budgets. "
          f"Coarse/fine proxy counts {coarse[0]}/{lod()[0]}; world, active cursor and history unchanged.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:4175/")
    parser.add_argument("--chrome")
    options = parser.parse_args()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=options.chrome, headless=True,
                        args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        try:
            verify_precision(browser.new_page(viewport={"width": 1440, "height": 900}), options.url)
        finally:
            browser.close()
