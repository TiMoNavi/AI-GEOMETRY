"""Export the adjacent Three.js scene in 250 deterministic 1080p frames."""
import base64
import functools
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
from urllib.parse import quote

from playwright.sync_api import sync_playwright


class Handler(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def render():
    folder = Path(__file__).resolve().parent
    show = folder.parents[2]
    scene = folder / "开场-对照表与点阵.html"
    server = ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(Handler, directory=str(show))
    )
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    url = f"http://127.0.0.1:{server.server_port}/" + quote(scene.relative_to(show).as_posix())
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("Install ffmpeg and add it to PATH.")
    try:
        with sync_playwright() as playwright, tempfile.TemporaryDirectory(dir=folder) as scratch:
            local_chrome = Path("C:/Program Files/Google/Chrome/Application/chrome.exe")
            browser = playwright.chromium.launch(
                executable_path=str(local_chrome) if local_chrome.exists() else None,
                args=["--enable-gpu", "--use-gl=angle", "--enable-unsafe-swiftshader"],
            )
            page = browser.new_page(viewport={"width": 1920, "height": 1080})
            page.on("pageerror", lambda message: print(message, flush=True))
            page.on("console", lambda m: print(m.text, flush=True) if m.type == "error" else None)
            page.goto(url + "?render", wait_until="load")
            page.wait_for_function("window.filmReady === true", timeout=60000)
            destination = Path(scratch) / "opening.mp4"
            encoder = subprocess.Popen(
                [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "image2pipe",
                 "-framerate", "25", "-c:v", "mjpeg", "-i", "pipe:0", "-an", "-c:v",
                 "libx264", "-threads", "4", "-crf", "16", "-preset", "fast",
                 "-pix_fmt", "yuv420p", "-color_range", "tv", "-colorspace", "bt709",
                 "-color_primaries", "bt709", "-color_trc", "bt709", "-vf",
                 "scale=in_range=full:out_range=tv:out_color_matrix=bt709", "-movflags",
                 "+faststart", str(destination)], stdin=subprocess.PIPE,
            )
            try:
                for frame in range(250):
                    encoded = page.evaluate("""frame => {
                      drawFrame(frame/25);
                      return document.querySelector('#film').toDataURL('image/jpeg',.985).split(',')[1];
                    }""", frame)
                    encoder.stdin.write(base64.b64decode(encoded))
                    if frame % 50 == 0:
                        print(f"{frame}/250", flush=True)
                encoder.stdin.close()
                if encoder.wait() != 0:
                    raise RuntimeError("ffmpeg encoding failed")
                destination.replace(scene.with_suffix(".mp4"))
            finally:
                if encoder.poll() is None:
                    encoder.kill()
                    encoder.wait()
                browser.close()
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    render()
