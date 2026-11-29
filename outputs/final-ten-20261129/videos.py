"""Record the workbench replay of each solver turn on the main document and its working copies."""
import json
from pathlib import Path
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from tempfile import TemporaryDirectory

from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
RESULT = HERE.parents[1] / "result"
SIZE = {"width": 1280, "height": 800}


def read(path):
    return json.loads(path.read_bytes())


def record_segment(browser, doc, trace, label, dest, call_count):
    with TemporaryDirectory(dir=dest.parent) as tmp:
        context = browser.new_context(viewport=SIZE, device_scale_factor=1, record_video_dir=tmp,
                                      record_video_size=SIZE)
        page = context.new_page()
        page.set_default_timeout(45000)
        origin = time.monotonic()
        try:
            page.goto(f"http://127.0.0.1:5173/project/{doc}/?trace_id={trace}", wait_until="domcontentloaded")
            start = page.get_by_role("button", name="连续回放本轮调用", exact=True)
            start.wait_for()
            page.locator(".replay-video-button:enabled").wait_for(timeout=90000)
            start.click()
            panel = page.locator(".history-playback")
            panel.wait_for()
            page.evaluate("""label => {
                const banner = document.createElement('div');
                Object.assign(banner.style, {position:'fixed',right:'12px',bottom:'8px',zIndex:99999,
                  font:'15px "Microsoft YaHei",sans-serif',color:'#fff',background:'#173651',
                  padding:'5px 12px',borderRadius:'5px',pointerEvents:'none'});
                banner.textContent=label;document.body.append(banner);
            }""", label)
            flash = panel.get_by_role("button", name="开启快闪播放", exact=True)
            if flash.count():
                flash.click()
            offset = max(0, time.monotonic() - origin - .5)
            previous = None
            changed = time.monotonic()
            advanced = 0
            last = ""
            while True:
                info = panel.evaluate("""e => ({
                    i:e.dataset.playIndex, end:!!e.querySelector('[aria-label="重新播放过程"]'),
                    next:!e.querySelector('[aria-label="下一项操作"]')?.disabled,
                    info:e.querySelector('nav[aria-label="操作过程导航"] small')?.textContent || ""
                })""")
                last = info["info"]
                if info["end"]:
                    break
                if previous != info["i"]:
                    previous, changed = info["i"], time.monotonic()
                # A dense query may contain thousands of subevents. Keep a sample on screen then advance.
                if time.monotonic() - changed > (0.9 if call_count > 160 else 3.5):
                    if not info["next"]:
                        break
                    panel.get_by_role("button", name="下一项操作").evaluate("b => b.click()")
                    play = panel.get_by_role("button", name="继续过程回放", exact=True)
                    if play.count():
                        play.evaluate("b => b.click()")
                    advanced += 1
                    changed = time.monotonic()
                page.wait_for_timeout(200)
            page.wait_for_timeout(650)
            video = page.video
        finally:
            context.close()
        source = video.path()
        duration = float(subprocess.check_output(["ffprobe","-v","error","-show_entries","format=duration",
                          "-of","default=nw=1:nk=1",str(source)], text=True).strip())
        skip = min(offset, max(0, duration - 1.5))
        subprocess.run(["ffmpeg","-y","-loglevel","error","-ss",f"{skip:.3f}","-i",str(source),
                        "-an","-vf","fps=20,setsar=1","-c:v","libx264","-threads","2","-preset","veryfast",
                        "-pix_fmt","yuv420p","-movflags","+faststart",str(dest)],check=True)
        return {"timeline_end":last, "sampled_operations":advanced}


def record_task(task):
    n = task["number"]
    folder = RESULT / f"task{n:02}"
    until = time.monotonic()+7200
    while not (folder/"verification.json").exists():
        if time.monotonic()>until:
            raise TimeoutError(f"Task {n} archive is unavailable")
        time.sleep(4)
    task = next(t for t in read(RESULT/"run.json")["tasks"] if t["number"]==n)
    result = folder/"回放.mp4"
    index = folder/"回放章节.json"
    if result.is_file() and index.is_file():
        return
    children = read(folder/"deliverables.json")["child_projects"]
    groups = [(task["document_id"],folder)] + [(c["document_id"],(folder/c["file"]).parent) for c in children]
    traces = [t["trace_id"] for t in read(folder/"agent.json")["turns"]]
    pieces = []
    for doc,where in groups:
        calls = read(where/"calls.json")
        for attempt,trace in enumerate(traces,1):
            rows=[c for c in calls if c.get("trace_id")==trace]
            if rows:
                pieces.append((attempt,min(c["started_at"] for c in rows),doc,trace,len(rows)))
    if not pieces:
        raise ValueError(f"Task {n} has no recorded calls")
    scratch = HERE/"clips"/f"task{n:02}"
    scratch.mkdir(parents=True,exist_ok=True)
    chapters=[]
    with sync_playwright() as pw:
        browser=pw.chromium.launch(channel="msedge",args=["--enable-unsafe-swiftshader",
                                    "--disable-background-timer-throttling","--disable-renderer-backgrounding"])
        try:
            for j,(attempt,_,doc,trace,count) in enumerate(sorted(pieces),1):
                dst=scratch/f"{j:02}.mp4"
                role="主工程" if doc==task["document_id"] else "工作副本 "+doc[:8]
                label=f"第 {n:02} 题 · 第 {attempt} 轮 · {role}"
                infofile=dst.with_suffix(".json")
                if not dst.exists() or not infofile.exists():
                    info=record_segment(browser,doc,trace,label,dst,count)
                    infofile.write_text(json.dumps(info,ensure_ascii=False),encoding="utf-8")
                chapters.append({"label":label,"document_id":doc,"trace_id":trace,"calls":count,**read(infofile)})
                print(f"Q{n:02} video {j}/{len(pieces)}",flush=True)
        finally:
            browser.close()
    listing=scratch/"concat.txt"
    listing.write_text("".join(f"file '{j:02}.mp4'\n" for j in range(1,len(chapters)+1)),encoding="ascii")
    staged=result.with_name("回放.tmp.mp4")
    subprocess.run(["ffmpeg","-y","-loglevel","error","-f","concat","-safe","1","-i",str(listing),
                    "-c","copy","-movflags","+faststart",str(staged)],check=True)
    staged.replace(result)
    index.write_text(json.dumps(chapters,ensure_ascii=False,indent=2),encoding="utf-8")
    print(f"Q{n:02} video ready",flush=True)


if __name__=="__main__":
    # Wait outside the recording pool so any newly archived task can start immediately.
    tasks=read(RESULT/"run.json")["tasks"]
    submitted=set()
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs=[]
        while len(submitted)<len(tasks):
            for t in tasks:
                n=t["number"]
                if n not in submitted and (RESULT/f"task{n:02}"/"verification.json").exists():
                    submitted.add(n)
                    jobs.append(pool.submit(record_task,t))
            time.sleep(3)
        for job in as_completed(jobs):
            job.result()
