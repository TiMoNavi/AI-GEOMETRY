"""录制第 07 题历史快照。相机、格内面片和切前切后的剖面均来自 AnGrid 原生视口。"""

import argparse
from pathlib import Path
import subprocess
import tempfile

from playwright.sync_api import sync_playwright


PROJECT = "http://127.0.0.1:5198/project/522bbf1ec0244a4484a713932504fa2c/"
CUT_PROJECT = "http://127.0.0.1:5198/project/4fae5e470ba04f26995f8ca7022740f5/"
OUTPUT = Path(__file__).with_name("07-曲面切球.mp4")
FPS = 25


def ease(p):
    return p * p * (3 - 2 * p)


class Recording:
    def __init__(self, page, stream, project):
        self.page = page
        self.stream = stream
        self.project = project
        self.frames = 0

    def call(self, number, legend):
        self.page.goto(f"{self.project.rstrip('/')}/?call={number}", wait_until="domcontentloaded")
        self.page.locator(".material-caption").get_by_text(legend, exact=False).first.wait_for()
        self.page.wait_for_function("document.fonts.status === 'loaded'")
        panel = self.page.locator(f'button[data-call-id="{number}"]').first
        if panel.count():
            panel.evaluate("""e => {
                const group = e.closest('details');
                if (group) group.open = true;
                e.scrollIntoView({block:'center'});
            }""")
        self.page.wait_for_timeout(160)

    def capture(self):
        self.page.evaluate("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        return self.page.screenshot(type="jpeg", quality=96)

    def frames_of(self, data, count=1):
        for _ in range(count):
            self.stream.write(data)
        self.frames += count

    def hold(self, count):
        self.frames_of(self.capture(), count)

    def orbit(self, dx, dy, count):
        rect = self.page.locator(".material-viewport").bounding_box()
        x, y = rect["x"] + .61 * rect["width"], rect["y"] + .51 * rect["height"]
        mouse = self.page.mouse
        mouse.move(x, y)
        mouse.down()
        for i in range(1, count + 1):
            progress = ease(i / count)
            mouse.move(x + progress * dx, y + progress * dy)
            self.hold(1)
        mouse.up()

    def section_view(self):
        # Match the sphere orientation when the native receipt changes the section plane.
        self.page.get_by_role("button", name="从 −Y 方向查看", exact=True).first.click()
        self.page.get_by_role("button", name="缩小", exact=True).first.click()
        rect = self.page.locator(".material-viewport").bounding_box()
        x, y = rect["x"] + .61 * rect["width"], rect["y"] + .51 * rect["height"]
        self.page.mouse.move(x, y)
        self.page.mouse.down()
        self.page.mouse.move(x - 32, y + 40, steps=12)
        self.page.mouse.up()

    def film(self):
        self.call(149, "实心格 0.80")
        self.section_view()
        self.hold(20)
        self.orbit(48, -10, 55)
        self.hold(25)
        self.orbit(-34, 11, 66)
        self.hold(24)
        # 0–7.60 s. One complete section contains the large solid and small boundary leaves.
        picker = self.page.locator(".material-inspector select")
        picker.select_option(label="D5 · Morton 1113")
        self.page.locator(".material-inspector > small").filter(has_text="33 片").wait_for()
        self.hold(34)
        self.orbit(-14, -1, 40)
        self.hold(56)
        # 12.80–17.40 s. The native section intersects the indexed original sphere at z=0.5 m.
        self.call(150, "截面积 2.35357")
        self.section_view()
        self.hold(18)
        self.orbit(46, -58, 70)
        self.hold(27)
        # 17.40–23.40 s. The committed result has its own stored octree and a flat boundary.
        self.call(160, "实心格 0.40")
        self.hold(24)
        self.orbit(22, -22, 76)
        self.hold(50)
        # 23.40–29.00 s. Roll underneath to exhibit the new cap and unchanged curved shell together.
        self.call(156, "封盖 254 个三角面")
        # The historical view has a built-in 1.5 s orbit. Let it settle before
        # using a standard side view so auto-framing cannot fight the recorded drag.
        self.page.wait_for_timeout(1650)
        self.page.get_by_role("button", name="从 +X 方向查看", exact=True).first.click()
        self.hold(15)
        self.orbit(32, -94, 95)
        self.hold(30)
        assert self.frames == 29 * FPS, self.frames


class CellCutRecording(Recording):
    def open_call(self, number):
        self.page.goto(f"{self.project}?call={number}", wait_until="domcontentloaded")
        self.page.get_by_text(f"调用记录 #{number} 的链接", exact=True).wait_for()
        self.page.get_by_role("button", name="收起操作历史").click()
        self.page.locator(".scene-surface canvas").first.wait_for()
        self.page.evaluate("document.fonts.ready")

    def film(self):
        self.open_call(788)
        self.page.get_by_text("stored_octree_cells", exact=True).first.wait_for()
        self.hold(29)
        self.open_call(790)
        self.page.get_by_role("button", name="单看此部件").click()
        slider = self.page.get_by_role("slider", name="事件序号")
        # 逐个选取回放中的真实事件。视口和右侧读数一起从根格推进到 D6。
        for event, count in [(1, 13), (2, 12), (9, 15), (14, 16), (36, 18), (55, 20), (80, 27)]:
            slider.evaluate("""(e, n) => {
                Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(e, String(n));
                e.dispatchEvent(new Event('input', {bubbles:true}));
            }""", event)
            self.hold(count)
        assert self.frames == 6 * FPS


def record(output, project, cell_cut=False):
    with tempfile.TemporaryDirectory(dir=output.parent) as folder:
        stage = Path(folder) / "cut.mp4"
        args = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "image2pipe", "-framerate", str(FPS),
                "-vcodec", "mjpeg", "-i", "pipe:0", "-an", "-vf",
                "scale=in_color_matrix=bt601:out_color_matrix=bt709:out_range=tv,setsar=1", "-c:v", "libx264",
                "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
                "-crf", "17", "-preset", "veryfast", "-threads", "4", "-pix_fmt", "yuv420p",
                "-movflags", "+faststart", str(stage)]
        with sync_playwright() as pw, subprocess.Popen(args, stdin=subprocess.PIPE) as encoder:
            browser = pw.chromium.launch(channel="msedge", args=["--enable-unsafe-swiftshader"])
            try:
                page = browser.new_page(viewport={"width": 1536, "height": 864}, device_scale_factor=1.25)
                recorder = CellCutRecording if cell_cut else Recording
                recorder(page, encoder.stdin, project).film()
            finally:
                browser.close()
                encoder.stdin.close()
            if encoder.wait():
                raise RuntimeError("切球录屏编码失败")
        stage.replace(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cell-cut", action="store_true", help="录制 A001 的实际裁格与裁后步进回放")
    parser.add_argument("--project")
    parser.add_argument("--output", type=Path)
    options = parser.parse_args()
    output = options.output or (OUTPUT.with_name("07-体素裁切实机.mp4") if options.cell_cut else OUTPUT)
    project = options.project or (CUT_PROJECT if options.cell_cut else PROJECT)
    record(output.resolve(), project, options.cell_cut)
