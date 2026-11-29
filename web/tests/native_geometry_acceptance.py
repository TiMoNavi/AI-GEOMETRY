"""Run native geometry and GLB export in Chromium against a temporary SQLite project.

From the repository root run python web/tests/native_geometry_acceptance.py.
Pass --chrome PATH to use an installed Chromium browser.
"""

import argparse
from contextlib import contextmanager
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread

import numpy as np
from playwright.sync_api import expect, sync_playwright
import trimesh


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from angrid.transport.server import create_server
from angrid.core.world import read_json


@contextmanager
def workbench(directory, *, preview=False):
    initial = {"record_format": 1, "branch": "main",
               "initial_world": read_json(ROOT / "examples/m1/empty.json"), "steps": []}
    with create_server(initial, db_path=directory / "world.sqlite3") as api:
        worker = Thread(target=api.serve_forever, daemon=True)
        worker.start()
        api_url = f"http://127.0.0.1:{api.server_port}"
        # Vite treats port 0 as its default (5173). An explicit ephemeral port keeps
        # browser tests off the workbench ports even while the desktop service restarts.
        with socket.socket() as port_probe:
            port_probe.bind(("127.0.0.1", 0))
            frontend_port = port_probe.getsockname()[1]
        script = """
            import {createServer} from 'vite';
            const server = await createServer({cacheDir: process.env.ANGRID_TEST_CACHE,
                logLevel: 'error', server: {host: '127.0.0.1',
                    port: Number(process.env.ANGRID_TEST_PORT), strictPort: true}});
            await server.listen();
            console.log('http://127.0.0.1:' + server.httpServer.address().port);
            process.stdin.resume();
            process.stdin.on('end', async () => { await server.close(); process.exit(0); });
        """
        if preview:
            script = """
                import {preview} from 'vite';
                const server = await preview({logLevel: 'error', preview: {
                    host: '127.0.0.1', port: Number(process.env.ANGRID_TEST_PORT), strictPort: true}});
                console.log('http://127.0.0.1:' + server.httpServer.address().port);
                process.stdin.resume();
                process.stdin.on('end', async () => { await server.close(); process.exit(0); });
            """
        try:
            with subprocess.Popen(["node", "--input-type=module", "-e", script], cwd=ROOT / "web",
                                  env={**os.environ, "ANGRID_API_URL": api_url,
                                       "ANGRID_TEST_PORT": str(frontend_port),
                                       "ANGRID_TEST_CACHE": str(directory / "vite-cache")},
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as vite:
                try:
                    url = vite.stdout.readline().strip()
                    assert url.startswith("http://127.0.0.1:"), "Vite did not publish its test URL"
                    yield url
                finally:
                    vite.stdin.close()
                    try:
                        vite.wait(timeout=8)
                    except subprocess.TimeoutExpired:
                        vite.terminate()
        finally:
            api.shutdown()
            worker.join()


def verify(browser, url, directory):
    with browser.new_context(viewport={"width": 1500, "height": 980}, accept_downloads=True) as context:
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"{url.rstrip('/')}/project/default/")
        expect(page.locator(".step-count")).to_have_text("步骤 0 / 0")
        panel = page.locator("details.native-tools")

        def operation(name):
            opener = page.get_by_role("button", name="打开工具调用", exact=True)
            if opener.is_visible():
                opener.click()
            if panel.get_attribute("open") is None:
                panel.locator("summary").click()
            menu = panel.get_by_role("combobox", name="操作", exact=True)
            expect(menu.locator(f'option[value="{name}"]')).to_be_enabled()
            menu.select_option(name)
            expect(panel.locator("form fieldset")).to_be_enabled()

        def click_call(button, tool, *, world_write=False):
            with page.expect_response(lambda response: response.url.endswith("/tools/call")
                                      and response.request.post_data_json.get("tool") == tool,
                                      timeout=60000) as pending:
                page.get_by_role("button", name=button, exact=True).click()
            reply = pending.value.json()
            assert reply["status"] == "ok", (tool, reply)
            if world_write:
                state = reply["state"]
                expect(page.locator(".step-count")).to_have_text(f"步骤 {state['head']} / {state['tip']}")
            return reply

        def read(tool, **args):
            reply = page.request.post(f"{url}/api/tools/call", data={"tool": tool, "args": args}).json()
            assert reply["status"] == "ok", (tool, reply)
            return reply["result"]

        def point(entity_id, x, step):
            return read("query_point_to_part", branch="main", step=step, entity_id=entity_id,
                        part_id="plate", point_m=[x, .0625, .0078125])["signed_distance_m"]

        def download(entity_id, mode, part=None):
            panel.get_by_role("combobox", name="目标实体", exact=True).select_option(entity_id)
            parts_menu = panel.get_by_role("combobox", name="只导出部件", exact=True)
            if part:
                parts_menu.select_option(part)
            panel.get_by_role("combobox", name="部件处理", exact=True).select_option(mode)
            panel.get_by_role("combobox", name="表面依据", exact=True).select_option("exact")
            with page.expect_download() as pending:
                result = click_call("下载 GLB", "model-export-geometry")["result"]
            path = directory / f"{entity_id}-{part or 'all'}-{mode}.glb"
            pending.value.save_as(path)
            assert pending.value.suggested_filename.endswith(".glb") and path.stat().st_size == result["byte_length"]
            scene = trimesh.load(path, force="scene", process=False)
            assert all(mesh.is_watertight and mesh.is_winding_consistent for mesh in scene.geometry.values())
            print(f"{entity_id}/{part or 'all'}/{mode}: {len(scene.geometry)} closed mesh(es), {result['triangle_count']} triangles, "
                  f"volume {scene.to_mesh().volume:.12f} m3")
            return scene

        for entity_id in ("A", "B"):
            operation("geometry-create-plate")
            panel.get_by_label("新实体 ID").fill(entity_id)
            click_call("生成平板", "instantiate_geometry_asset", world_write=True)
        state = read("state_read")
        solid_ref = state["world"]["entities"][0]["geometry_ref"]
        assert state["world"]["entities"][1]["geometry_ref"] == solid_ref
        assert state["selection"] == ["B"]
        page.get_by_label("X 位移（米）").fill("0.125")
        click_call("移动选区", "translate", world_write=True)
        click_call("选中顶层", "select_top", world_write=True)
        assert set(read("state_read")["selection"]) == {"A", "B"}

        operation("geometry-edit-plate-hole")
        panel.get_by_role("combobox", name="目标实体", exact=True).select_option("A")
        width = panel.get_by_label("宽（米）", exact=True)
        depth = panel.get_by_label("深（米）", exact=True)
        width.fill("0.0625")
        depth.fill("0.0625")
        original_step = read("state_read")["step"]
        first_preview = click_call("预览通孔", "geometry-preview-plate-hole")["result"]
        expect(panel.get_by_label("通孔俯视预览")).to_be_visible()
        width.fill("0.03125")
        depth.fill("0.03125")
        expect(panel.get_by_role("button", name="提交预览")).to_have_count(0)
        candidate = click_call("预览通孔", "geometry-preview-plate-hole")["result"]
        assert candidate["before_ref"] == solid_ref == first_preview["before_ref"]
        assert candidate["after_ref"] != first_preview["after_ref"]
        assert read("state_read")["step"] == original_step
        assert np.isclose(point("A", .0625, original_step), -.0078125)
        edited = click_call("提交预览", "geometry-edit-plate-hole", world_write=True)
        assert np.isclose(point("A", .0625, edited["state"]["head"]), .015625)
        assert np.isclose(point("B", .1875, edited["state"]["head"]), -.0078125)

        operation("geometry-create-assembly")
        panel.get_by_label("新实体 ID").fill("pair")
        click_call("创建装配", "geometry-create-assembly", world_write=True)
        for entity_id in ("A", "B"):
            operation("geometry-reparent-entity")
            panel.get_by_role("combobox", name="目标实体", exact=True).select_option(entity_id)
            panel.get_by_role("combobox", name="父部件", exact=True).select_option("pair")
            click_call("更改父部件", "geometry-reparent-entity", world_write=True)
        assert read("state_read")["selection"] == ["pair"]
        page.get_by_label("X 位移（米）").fill("0.5")
        moved = click_call("移动选区", "translate", world_write=True)["state"]
        members = read("geometry-list-children", entity_id="pair")["children"]
        assert {m["id"]: m["world_translation_m"] for m in members} == {"A": [.5, 0, 0], "B": [.625, 0, 0]}
        assert np.isclose(point("A", .5625, moved["head"]), .015625)
        assert np.isclose(point("B", .6875, moved["head"]), -.0078125)

        operation("model-export-geometry")
        areas = {}
        for mode, shells in (("parts", 2), ("assembly", 1)):
            scene = download("pair", mode)
            assert len(scene.geometry) == shells
            mesh = scene.to_mesh()
            np.testing.assert_allclose(mesh.bounds, [[.5, 0, -.125], [.75, .015625, 0]], atol=1e-7)
            volume = (2 * .125**2 - .03125**2) * .015625
            np.testing.assert_allclose(mesh.volume, volume, rtol=1e-6)
            areas[mode] = mesh.area
        np.testing.assert_allclose(areas["parts"] - areas["assembly"], 2 * .125 * .015625, atol=1e-7)
        assert read("state_read")["step"] == moved["head"]
        page.reload()
        expect(page.locator(".step-count")).to_have_text(f"步骤 {moved['head']} / {moved['tip']}")
        assert np.isclose(point("A", .5625, moved["head"]), .015625)

        operation("generate_chair_asset")
        panel.get_by_label("新实体 ID").fill("chair")
        click_call("生成参数椅子", "instantiate_geometry_asset", world_write=True)
        assert read("state_read")["selection"] == ["chair"]
        operation("model-export-geometry")
        parts = download("chair", "parts")
        assert set(parts.geometry) == {"seat", "back", "leg_front_left", "leg_front_right",
                                       "leg_back_left", "leg_back_right"}
        assembly = download("chair", "assembly")
        assert len(assembly.geometry) == 1
        for scene in (parts, assembly):
            np.testing.assert_allclose(scene.extents, [.4, .8, .4], atol=1e-7)
            np.testing.assert_allclose(scene.to_mesh().volume, .019, rtol=1e-6)
        seat = download("chair", "parts", part="seat")
        assert set(seat.geometry) == {"seat"}
        np.testing.assert_allclose(seat.bounds, [[0, .4, -.4], [.4, .45, 0]], atol=1e-7)
        np.testing.assert_allclose(seat.to_mesh().volume, .008, rtol=1e-6)
        target = panel.get_by_role("combobox", name="目标实体", exact=True)
        target.select_option("pair")
        parts_menu = panel.get_by_role("combobox", name="只导出部件", exact=True)
        expect(parts_menu).to_have_count(0)
        target.select_option("chair")
        expect(parts_menu).to_have_value("")
        assert not errors, errors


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
