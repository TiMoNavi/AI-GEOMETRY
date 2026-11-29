"""Capture the real 06 workbench from a running frontend and its archived API.

Run with Python, Playwright/Chrome, Pillow, requests and FFmpeg installed.
ANGRID_FRONT and ANGRID_ARCHIVE_API can override the two local endpoints.
"""
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
import json
import math
import os
import subprocess

import requests
from PIL import Image, ImageDraw
from playwright.sync_api import sync_playwright, expect

FRONT = os.getenv("ANGRID_FRONT", "http://127.0.0.1:5173").rstrip("/")
BACK = os.getenv("ANGRID_ARCHIVE_API", "http://127.0.0.1:8916").rstrip("/")
DOCUMENT = "0dc5ac79109444b9b2c92ea3d9acd2a6"
OUTPUT = Path(__file__).with_name("端侧预览与历史回放.mp4")
SIZE = (1920, 1080)
DPR = 1.25
VIEWSIZE = {"width": 1536, "height": 864}
ROUNDFACES = "2,396"
SQUAREFACES = "924"


def smooth(progress):
    v = min(1.0, max(0.0, progress))
    return v * v * (3.0 - 2.0 * v)


def bridge(route):
    req = route.request
    url = urlsplit(req.url)
    upstream = BACK + url.path + ("?" + url.query if url.query else "")
    response = requests.request(req.method, upstream, data=req.post_data_buffer,
                                headers={k: v for k, v in req.headers.items() if k in ("accept", "content-type")},
                                timeout=70)
    route.fulfill(status=response.status_code, content_type=response.headers.get("content-type"), body=response.content)


def row(page, index):
    return page.locator(f'[data-history-step="{index}"] .history-row')


def capture(page):
    png = page.screenshot()
    image = Image.open(BytesIO(png)).convert("RGB")
    assert image.size == SIZE
    return image


def front_pose(page, azimuth, elevation):
    # OrbitControls uses a full turn per canvas height. Start from the actual view cube.
    page.get_by_role("button", name="从 −Y 方向查看", exact=True).first.click()
    height = page.locator("canvas").bounding_box()["height"]
    page.mouse.move(1040, 425)
    page.mouse.down()
    page.mouse.move(1040 - azimuth * height / 360, 425 + elevation * height / 360, steps=3)
    page.mouse.up()
    page.get_by_role("button", name="放大", exact=True).click()
    page.mouse.move(1468, 70)


def choose(page, index, facecount):
    row(page, index).click()
    caption = page.locator(".source-caption")
    expect(caption).to_contain_text(facecount + " 个三角面", timeout=45000)
    caption.get_by_role("combobox").select_option(label="window-pane 整件")
    expect(row(page, index)).to_have_attribute("aria-current", "step")
    page.wait_for_timeout(250)


def set_history_scroll(page):
    row(page, 2).evaluate('(el)=>el.scrollIntoView({block:"start"})')


def point(page, index):
    bounds = row(page, index).bounding_box()
    return (bounds["x"] + 32, bounds["y"] + 25)


def cursor(frame, position, age):
    # The pointer follows the click coordinates used for the native history rows.
    x, y = (round(i * DPR) for i in position)
    overlay = Image.new("RGBA", frame.size)
    draw = ImageDraw.Draw(overlay)
    if 0 <= age < 11:
        radius = 6 + age * 2.4
        draw.ellipse((x-radius, y-radius, x+radius, y+radius), width=3,
                     outline=(175, 221, 255, int((1-age/11)*220)))
    shape = [(x,y),(x+1,y+25),(x+8,y+19),(x+13,y+30),(x+18,y+27),
             (x+13,y+17),(x+23,y+16),(x,y)]
    draw.polygon(shape, fill=(251,253,255,255))
    draw.line(shape, fill=(7,18,32,255), width=2, joint="curve")
    return Image.alpha_composite(frame.convert("RGBA"), overlay).convert("RGB")


def travel(a, b, t, bow=0):
    v = smooth(t)
    return (a[0] + (b[0]-a[0])*v, a[1] + (b[1]-a[1])*v - bow*math.sin(v*math.pi))


def opening_pullback(frame, i, center):
    amount = 1 - smooth(i/33)
    # Start with a 625px view of the round aperture, expanding to the native full frame.
    crop_width = SIZE[0] / (1 + amount * 2.1)
    crop_height = crop_width * SIZE[1] / SIZE[0]
    cx = SIZE[0]/2 + (center[0] - SIZE[0]/2)*amount
    cy = SIZE[1]/2 + (center[1] - SIZE[1]/2)*amount
    left = max(0, min(SIZE[0]-crop_width, cx-crop_width/2))
    top = max(0, min(SIZE[1]-crop_height, cy-crop_height/2))
    return frame.transform(SIZE, Image.Transform.EXTENT,
                           (left, top, left+crop_width, top+crop_height), Image.Resampling.BICUBIC)


def collect(work):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True, args=["--use-angle=swiftshader","--enable-unsafe-swiftshader"])
        page = browser.new_page(viewport=VIEWSIZE, device_scale_factor=DPR, reduced_motion="reduce")
        page.route(FRONT + "/api/**", bridge)
        page.goto(FRONT + "/project/" + DOCUMENT + "/", wait_until="domcontentloaded")
        row(page, 4).wait_for(timeout=65000)
        page.get_by_role("button", name="收起工程 AI").click()
        page.get_by_role("separator", name="左侧栏宽度").press("End")
        choose(page, 4, ROUNDFACES)
        front_pose(page, -12, 17)
        set_history_scroll(page)
        capture(page).save(work / "open.png")

        page.get_by_role("button", name="查看立方格").click()
        page.wait_for_function("Number(document.querySelector('canvas')?.dataset.surfaceCellCount)>0",
                               timeout=50000)
        front_pose(page, -12, 17)
        set_history_scroll(page)
        canvas = page.locator("canvas").bounding_box()
        h = canvas["height"]
        page.mouse.move(1035, 425)
        page.mouse.down()
        for i in range(27, 104):
            # Cross the facade to reveal both side walls, returning to the near-front history view.
            if i <= 72:
                az = -12 + 55 * smooth((i-28)/44)
                el = 17 + 14 * smooth((i-28)/44)
            else:
                az = 43 - 35 * smooth((i-72)/27)
                el = 31 - 14 * smooth((i-72)/27)
            page.mouse.move(1035 - (az+12)*h/360, 425+(el-17)*h/360)
            capture(page).save(work / f'grid{i:03}.jpg', quality=97, subsampling=0)
        page.mouse.up()
        page.get_by_role("button", name="查看源曲面").click()
        choose(page, 4, ROUNDFACES)
        front_pose(page, 8, 17)
        set_history_scroll(page)
        capture(page).save(work / "round.png")
        points = {2: point(page, 2), 4: point(page, 4)}
        choose(page, 2, SQUAREFACES)
        capture(page).save(work / "square.png")
        choose(page, 4, ROUNDFACES)
        capture(page).save(work / "end.png")
        (work/"points.json").write_text(json.dumps(points))
        browser.close()


def encode(work):
    opening, rounded, square, ending = [Image.open(work/name).convert("RGB") for name in ("open.png","round.png","square.png","end.png")]
    points = {int(k): tuple(v) for k,v in json.loads((work/"points.json").read_text()).items()}
    proc = subprocess.Popen(["ffmpeg","-y","-v","error","-f","rawvideo","-pix_fmt","rgb24",
        "-s","1920x1080","-r","25","-i","-","-an","-c:v","libx264","-preset","fast","-crf","15",
        "-pix_fmt","yuv420p","-movflags","+faststart",str(OUTPUT)], stdin=subprocess.PIPE)
    for i in range(200):
        if i < 27:
            frame = opening
        elif i < 104:
            grid = Image.open(work/f'grid{i:03}.jpg').convert("RGB")
            if i < 32:
                frame = Image.blend(opening,grid,smooth((i-27)/4))
            elif i >= 100:
                frame = Image.blend(grid,rounded,smooth((i-99)/4))
            else:
                frame = grid
        elif i < 125:
            frame = rounded
        elif i < 168:
            frame = square
        else:
            frame = ending
        if i < 33:
            frame = opening_pullback(frame, i, (1184, 498))
        if i >= 103:
            if i < 125:
                pos = travel((1050,446), points[2], (i-103)/19, 38)
            elif i < 150:
                pos = points[2]
            elif i < 168:
                pos = travel(points[2], points[4], (i-150)/15,-10)
            else:
                pos = points[4]
            age = i-168 if i>=168 else i-125
            frame = cursor(frame, pos, age)
        proc.stdin.write(frame.tobytes())
    proc.stdin.close()
    if proc.wait():
        raise RuntimeError("FFmpeg did not complete")


if __name__ == "__main__":
    cache = os.getenv("ANGRID_HUMAN_CAPTURE_CACHE")
    if cache:
        folder = Path(cache)
        folder.mkdir(parents=True, exist_ok=True)
        if not (folder/"points.json").exists():
            collect(folder)
        encode(folder)
    else:
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            collect(folder)
            encode(folder)

