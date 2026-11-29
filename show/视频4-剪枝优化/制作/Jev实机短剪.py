"""从第 09 题原工程回放四个调用，录制全窗口 12 秒。需要 Playwright、Edge 和 FFmpeg。"""

from argparse import ArgumentParser
import json
import math
from pathlib import Path
import subprocess
import tempfile

from playwright.sync_api import Page, sync_playwright


ROOT = Path(__file__).resolve().parents[1]
REVIEW = ROOT.parents[1] / "experiments/geometry_tool_bakeoff/window-picture-frame-agent-review.json"
OUTPUT = ROOT / "窗户还是画框-Jev与剪枝.mp4"
FPS = 25


def open_call(page, project, number):
    page.goto(f"{project.rstrip('/')}/?call={number}")
    page.get_by_text(f"调用 #{number}", exact=True).first.wait_for()
    row = page.locator(f".step-observations button[data-call-id='{number}']")
    row.evaluate("""e => {
        e.closest('details').open = true;
        e.scrollIntoView({block: 'center'});
    }""")
    page.locator(".scene-surface canvas").first.wait_for()
    page.evaluate("document.fonts.ready")


def seek_event(page, number, action, morton):
    slider = page.get_by_role("slider", name="事件序号", exact=True)
    slider.evaluate("""(input, value) => {
        const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
        setter.call(input, String(value));
        input.dispatchEvent(new Event('input', {bubbles: true}));
    }""", number)
    page.locator(f'.operation-event-player[data-event-index="{number-1}"]'
                 f'[data-event-action="{action}"][data-event-morton="{morton}"]').wait_for()


def move_camera(page, dx, dy, button):
    page.mouse.move(745, 398)
    page.mouse.down(button=button)
    page.mouse.move(745+dx, 398+dy)
    page.mouse.up(button=button)


def ease(i, count):
    fraction = i / count
    return fraction*fraction*(3 - 2*fraction)


class CameraRecording:
    def __init__(self, page: Page, stream):
        self.page = page
        self.stream = stream
        self.frames = 0

    def record(self, count=1):
        self.page.evaluate("new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
        frame = self.page.screenshot(type="jpeg", quality=96)
        for _ in range(count):
            self.stream.write(frame)
        self.frames += count

    def drag(self, dx, dy, frames, button="left"):
        mouse = self.page.mouse
        mouse.move(745, 398)
        mouse.down(button=button)
        for i in range(1, frames+1):
            progress = ease(i, frames)
            mouse.move(745+dx*progress, 398+dy*progress)
            self.record()
        mouse.up(button=button)

    def dolly(self, factor, frames):
        # Drive the same OrbitControls wheel used when an operator zooms the model.
        delta = 100 * math.log(factor) / math.log(0.95)
        self.page.mouse.move(745, 398)
        for i in range(1, frames+1):
            self.page.mouse.wheel(0, delta*(ease(i, frames)-ease(i-1, frames)))
            self.record()


def record_project(recording, project):
    page = recording.page

    open_call(page, project, 5)
    decision = page.locator(".decision-details")
    decision.locator("summary").click()
    candidates = decision.locator("select")
    candidates.evaluate("e => e.scrollIntoView({block: 'center'})")
    selected = candidates.locator("option").all_text_contents()
    if len(selected) != 22 or sum("已入选" in text for text in selected) != 6:
        raise ValueError("调用 #5 的候选集合与归档不符")
    page.get_by_text("已入选 C002", exact=False).first.wait_for()
    recording.record(14)
    recording.drag(24, -2, 37)
    recording.record(8)
    candidates.select_option("C002")
    page.get_by_label("候选区域投影").wait_for()
    recording.record(10)
    recording.dolly(1.12, 23)
    recording.record(8)

    open_call(page, project, 6)
    seek_event(page, 22, "prune", 2343)
    page.locator(".operation-event-player").evaluate("e => e.scrollIntoView({block: 'center'})")
    # Centre the shared west end of the wall before magnifying the neighbouring 10 cm cells.
    move_camera(page, 305, -5, "right")
    for _ in range(4):
        page.get_by_role("button", name="放大", exact=True).click()
    recording.dolly(1.48, 29)
    recording.record(17)
    for number, morton in ((23, 2342), (24, 2341), (25, 2340)):
        seek_event(page, number, "prune", morton)
        recording.record(2)
    seek_event(page, 26, "select", 2336)
    recording.record(13)
    recording.dolly(1.12, 21)
    recording.record(14)

    for number, pan in ((16, 245), (17, -245)):
        open_call(page, project, number)
        view = page.locator(".material-viewport[data-material-view='section']")
        view.get_by_text("格内原面片", exact=True).wait_for()
        # Both native section views retain the translucent source shell and its cut lines.
        move_camera(page, pan, 0, "right")
        page.get_by_role("button", name="放大", exact=True).click()
        recording.record(4)
        recording.dolly(1.38, 27)
        recording.record(19)


def export(output, project):
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        encoded = Path(temp) / "workbench.mp4"
        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "image2pipe", "-vcodec", "mjpeg",
               "-framerate", str(FPS), "-i", "pipe:0", "-an", "-c:v", "libx264", "-preset", "veryfast",
               "-threads", "4", "-crf", "15", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(encoded)]
        with sync_playwright() as playwright, subprocess.Popen(cmd, stdin=subprocess.PIPE) as encoder:
            browser = playwright.chromium.launch(channel="msedge", headless=True,
                                                  args=["--enable-unsafe-swiftshader", "--use-angle=swiftshader"])
            try:
                page = browser.new_page(viewport={"width": 1536, "height": 864}, device_scale_factor=1.25)
                recording = CameraRecording(page, encoder.stdin)
                record_project(recording, project)
                if recording.frames != 12 * FPS:
                    raise ValueError(f"实际录得 {recording.frames} 帧")
            finally:
                browser.close()
                encoder.stdin.close()
            if encoder.wait():
                raise RuntimeError("FFmpeg 编码失败")
        probe = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                         "stream=width,height,nb_frames,r_frame_rate", "-of", "json", str(encoded)])
        stream = json.loads(probe)["streams"][0]
        if (stream["width"], stream["height"], stream["nb_frames"], stream["r_frame_rate"]) != (1920, 1080, "300", "25/1"):
            raise ValueError(f"视频格式不符 {stream}")
        encoded.replace(output)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--project", help="原工程已恢复至其他地址时指定工作台 URL")
    args = parser.parse_args()
    project_url = args.project or json.loads(REVIEW.read_text(encoding="utf-8"))["project"]
    export(args.output.resolve(), project_url)

