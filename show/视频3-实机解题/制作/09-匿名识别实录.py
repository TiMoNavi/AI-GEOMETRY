"""重录第 09 题的历史工作台、结构回执、单椅和原位拆分。"""
import subprocess
import tempfile
from io import BytesIO
from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright


HERE = Path(__file__).resolve().parent
ROOT = "http://127.0.0.1:5173"
ORIGINAL = "42a876a0a2684a71839040f596bfe0b6"
COPY = "21fb01dd87964fceb6796a9a33cde498"
FPS = 25


def orbit(page, dx, dy=0):
    rect = page.locator(".scene-surface canvas").first.bounding_box()
    x = rect["x"] + rect["width"] * .45
    y = rect["y"] + rect["height"] * .49
    page.mouse.move(x,y)
    page.mouse.down()
    page.mouse.move(x + dx, y + dy, steps=4)
    page.mouse.up()


def open_view(page, project, n):
    page.goto(f"{ROOT}/project/{project}/?call={n}", wait_until="domcontentloaded")
    page.get_by_text(f"调用记录 #{n} 的链接", exact=True).wait_for(state="attached", timeout=35000)
    page.locator(".scene-surface canvas").first.wait_for()
    rail_names = ("收起操作历史",) if n == 4521 else ("收起操作历史","收起调用记录")
    for name in rail_names:
        button = page.get_by_role("button", name=name, exact=True)
        if button.is_visible():
            button.click()
    page.wait_for_timeout(350)


def seek(page, n):
    slider=page.get_by_role("slider",name="事件序号",exact=True)
    slider.evaluate("""(e,n)=>{Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(e,String(n));
        e.dispatchEvent(new Event('input',{bubbles:true}));}""",n)


def show_receipt(page, word=None):
    group = page.get_by_text("结果摘要", exact=True).last.locator("..")
    group.locator("summary").click()
    pre = group.locator("pre").last
    pre.wait_for()
    pre.scroll_into_view_if_needed()
    # Scroll the actual JSON viewer to the requested property.
    if word is None:
        return
    pre.evaluate("""(e, word) => {
        const it=document.createTreeWalker(e,NodeFilter.SHOW_TEXT);
        let node;
        while(node=it.nextNode()) {
            if(!node.textContent.includes(word)) continue;
            const line=node.parentElement, panel=e.parentElement;
            panel.scrollTop+=line.getBoundingClientRect().top-panel.getBoundingClientRect().top-20;
            return;
        }
        throw Error(word);
    }""", word)


def shoot(page, stream):
    def frame(repeat=1, zoom=1):
        page.evaluate("new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")
        image=page.screenshot(type="jpeg",quality=95)
        if zoom > 1:
            # Crop the recorded pixels toward the native JSON control.
            original=Image.open(BytesIO(image))
            w,h=original.size
            box=page.locator(".log-json[open] .ui-codec__scroll").last.bounding_box()
            x=(box["x"]+box["width"]/2)*w/1440
            y=(box["y"]+box["height"]/2)*h/810
            cw,ch=w/zoom,h/zoom
            left=min(w-cw,max(0,x-.65*cw))
            top=min(h-ch,max(0,y-.5*ch))
            buff=BytesIO()
            original.resize((w,h),Image.Resampling.LANCZOS,box=(left,top,left+cw,top+ch)).save(buff,format="JPEG",quality=94)
            image=buff.getvalue()
        for _ in range(repeat):
            stream.write(image)

    open_view(page,ORIGINAL,4521)
    orbit(page,275)
    for _ in range(40):
        orbit(page,.9)
        frame(5)
    for event,hold in [(3,18),(6,18),(9,18),(14,18),(25,18)]:
        seek(page,event)
        frame(hold)
    show_receipt(page, '"cells"')
    frame(85,1.65)

    # The isolated watertight child distinguishes empty space around the four
    # legs. Its recorded 6 x 6 slice fits in the native JSON receipt.
    open_view(page,COPY,4829)
    page.get_by_role("button", name="单看此部件", exact=True).click()
    orbit(page, 24, -12)
    page.get_by_title('打开调用记录',exact=True).click()
    show_receipt(page,'"rows"')
    raw=page.locator(".log-json[open] pre").last.inner_text()
    assert '"~...~."' in raw and '"......"' in raw
    for step in range(13):
        frame(3,1+step/12*1.15)
    frame(86,2.15)
    page.get_by_role("slider", name="事件序号", exact=True).scroll_into_view_if_needed()
    for event,hold in [(3,20),(8,20),(15,15),(33,20)]:
        seek(page,event)
        frame(hold)

    open_view(page,COPY,4758)
    focus=page.get_by_role("button", name="聚焦本页面片",exact=True)
    if focus.is_visible():
        focus.click()
    for _ in range(5):
        orbit(page,1.2)
        frame(7)
    # At 24.40 s, the first screenshot frame coincides with the spoken cue.
    page.goto((HERE/"09-单椅六视图.png").as_uri())
    page.locator("img").wait_for()
    frame(215)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=HERE) as temp, sync_playwright() as pw:
        browser=pw.chromium.launch(channel="msedge",headless=True,args=["--enable-unsafe-swiftshader"])
        pg=browser.new_page(viewport={"width":1440,"height":810},device_scale_factor=4/3)
        out=Path(temp)/"result.mp4"
        cmd=["ffmpeg","-v","error","-f","image2pipe","-framerate",str(FPS),"-vcodec","mjpeg",
             "-i","pipe:0","-vf","setsar=1","-an","-c:v","libx264","-threads","4","-crf","17",
             "-pix_fmt","yuv420p","-preset","veryfast","-movflags","+faststart",str(out)]
        with subprocess.Popen(cmd,stdin=subprocess.PIPE) as encoder:
            try:
                shoot(pg,encoder.stdin)
            finally:
                encoder.stdin.close()
                browser.close()
            if encoder.wait():
                raise RuntimeError("FFmpeg 导出失败")
        out.replace(HERE/"09-匿名识别.mp4")
