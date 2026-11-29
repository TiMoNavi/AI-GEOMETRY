"""录制第 08 题移椅副本的原生工作台，使用 #4585 粗筛和 #4597 连续扫掠。"""
from pathlib import Path
import json
import subprocess
import tempfile

from playwright.sync_api import sync_playwright


HERE = Path(__file__).resolve().parent
PROJECT = "http://127.0.0.1:5173/project/2044c136c86c55e1b3b93ba1db6044e0/"
OUTPUT = HERE / "08-开门碰椅.mp4"
FPS = 25


def close_drawers(page):
    for title in ("收起操作历史", "收起调用记录"):
        button = page.get_by_title(title, exact=True)
        if button.count():
            button.click()


def drag(page, dx, dy, button):
    page.mouse.move(680, 390)
    page.mouse.down(button=button)
    page.mouse.move(680 + dx, 390 + dy)
    page.mouse.up(button=button)


def angle(page, value):
    page.locator('#rotation-angle').evaluate("""(el,value) => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(el,String(value));
      el.dispatchEvent(new Event('input',{bubbles:true}));
    }""", value)


def capture(page, stream):
    frames = 0

    def record(count=1):
        nonlocal frames
        page.evaluate("new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")
        frame = page.screenshot(type="jpeg", quality=94)
        for _ in range(count):
            stream.write(frame)
        frames += count

    page.goto(PROJECT + "?call=4585")
    page.get_by_text("调用 #4585", exact=True).first.wait_for()
    close_drawers(page)
    page.get_by_role('button', name='单看本步对象').wait_for()
    page.evaluate("document.fonts.ready")
    record(28)
    page.mouse.move(680, 390)
    page.mouse.down()
    for i in range(1, 48):
        page.mouse.move(680 + 25*i/47, 390 - 7*i/47)
        record()
    page.mouse.up()
    page.get_by_role('button', name='单看本步对象').click()
    record(17)
    page.mouse.move(680, 390)
    page.mouse.down()
    for i in range(1, 59):
        u = i / 58
        page.mouse.move(680 - 160*u*u*(3-2*u), 390 + 43*u)
        record()
    page.mouse.up()
    page.get_by_title('打开调用记录', exact=True).click()
    panel = page.locator('details').filter(has=page.locator('summary', has_text='结果摘要')).last
    panel.locator('summary').click()
    panel.locator('pre').first.scroll_into_view_if_needed()
    record(50)

    page.goto(PROJECT + "?call=4821")
    slider = page.get_by_role('slider', name='事件序号')
    slider.wait_for()
    page.get_by_role('button', name='收起操作历史').click()
    page.get_by_role('button', name='单看此部件').click()
    for event, hold in [(1, 10), (3, 10), (8, 10), (15, 13), (25, 17)]:
        slider.evaluate("""(e,n) => {
            Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(e,String(n));
            e.dispatchEvent(new Event('input',{bubbles:true}));
        }""", event)
        record(hold)

    page.goto(PROJECT + "?call=4597")
    page.get_by_text("调用 #4597", exact=True).first.wait_for()
    page.get_by_role('button', name='显示碰撞过程').click()
    page.locator('#rotation-angle').wait_for()
    close_drawers(page)
    lower = float(page.locator('#rotation-angle').get_attribute('min'))
    assert lower == 9.140625
    angle(page, lower)
    drag(page, -78, -40, 'right')
    for _ in range(6):
        page.get_by_role('button', name='放大', exact=True).click()
    record(9)
    first_contact = 20.907600486439158
    for i in range(1, 109):
        u = i/108
        angle(page, lower + (first_contact-lower)*u*u*(3-2*u))
        record()
    page.locator('.rotation-panel').get_by_role('button', name='20.9°', exact=True).click()
    page.locator('.rotation-panel strong[data-relation="接触"]').wait_for()
    page.locator('.source-caption select').select_option(label='C-door-moving / C011')
    record(16)
    for i in range(1, 31):
        page.mouse.move(680, 390)
        page.mouse.wheel(0, -2.6)
        record()
    record(27)
    assert frames == 18*FPS, frames


def main():
    with tempfile.TemporaryDirectory(prefix='door-film-', dir=HERE) as scratch:
        out = Path(scratch) / 'door.mp4'
        cmd = ['ffmpeg','-hide_banner','-loglevel','error','-f','image2pipe','-vcodec','mjpeg',
               '-framerate',str(FPS),'-i','pipe:0','-an','-c:v','libx264','-threads','4',
               '-preset','veryfast','-crf','16','-pix_fmt','yuv420p','-movflags','+faststart',str(out)]
        with sync_playwright() as pw, subprocess.Popen(cmd,stdin=subprocess.PIPE) as encoder:
            browser=pw.chromium.launch(channel='msedge',args=['--enable-unsafe-swiftshader'])
            try:
                page=browser.new_page(viewport={'width':1280,'height':720}, device_scale_factor=1.5)
                capture(page,encoder.stdin)
            finally:
                encoder.stdin.close()
                browser.close()
            if encoder.wait():
                raise RuntimeError("FFmpeg 编码失败")
        video=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_streams',
                                                '-of','json',str(out)]))['streams'][0]
        assert (video['width'],video['height'],int(video['nb_frames'])) == (1920,1080,450)
        out.replace(OUTPUT)


if __name__ == '__main__':
    main()
