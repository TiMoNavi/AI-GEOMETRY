"""合成框角取样与遍历复现、旧工程未决回执和 Jev 工作台回放。"""

import base64
import re
import subprocess
import tempfile
from pathlib import Path


HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
RECEIPT = HERE / "框后贯通-旧工程回执.mp4"
WORKBENCH = ROOT / "窗户还是画框-Jev与剪枝.mp4"
DEMO = ROOT / "墙面遍历退化.mp4"
OUTPUT = ROOT / "窗户还是画框-含遍历退化.mp4"
CAPTIONS = HERE / "寻窗剪辑旁白.vtt"

# (素材, 入点, 出点, 成片章节)
SHOTS = [
    (DEMO, 0, 18, "在三维工作台重放框角与遍历"),
    (RECEIPT, 0, 3, "旧工程的框后贯通检查"),
    (WORKBENCH, 0, 4, "Jev 挑选候选区域"),
    (WORKBENCH, 4, 8, "切层剪枝"),
    (WORKBENCH, 8, 12, "窗与画框"),
]


def export():
    with tempfile.TemporaryDirectory(dir=HERE, prefix="render-") as scratch:
        work = Path(scratch)
        args = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin"]
        chapters = [";FFMETADATA1"]
        elapsed = 0
        for path, start, end, name in SHOTS:
            duration = end - start
            args.extend(["-threads", "2", "-ss", str(start), "-t", str(duration), "-i", str(path)])
            chapters.extend(["[CHAPTER]", "TIMEBASE=1/1000", f"START={elapsed * 1000}",
                             f"END={(elapsed + duration) * 1000}", f"title={name}"])
            elapsed += duration
        metadata = work / "chapters.txt"
        metadata.write_text("\n".join(chapters) + "\n", encoding="utf-8")
        subtitles = len(SHOTS)
        args.extend(["-i", str(CAPTIONS), "-f", "ffmetadata", "-i", str(metadata)])
        segments = [f"[{i}:v:0]setsar=1,setpts=PTS-STARTPTS[v{i}]" for i in range(len(SHOTS))]
        sources = "".join(f"[v{i}]" for i in range(len(SHOTS)))
        segments.append(f"{sources}concat=n={len(SHOTS)}:v=1:a=0[out]")
        rendered = work / "cut.mp4"
        args.extend(["-filter_complex_threads", "2", "-filter_complex", ";".join(segments),
                     "-map", "[out]", "-map", f"{subtitles}:s:0", "-map_metadata:g", str(subtitles + 1),
                     "-map_chapters", str(subtitles + 1), "-c:v", "libx264", "-preset", "veryfast",
                     "-crf", "17", "-threads", "4", "-pix_fmt", "yuv420p", "-c:s", "mov_text",
                     "-metadata:s:s:0", "language=zho", "-disposition:s:0", "default",
                     "-movflags", "+faststart", str(rendered)])
        subprocess.run(args, check=True)
        # A browser opening index.html from disk cannot fetch an adjacent WebVTT file.
        # Package the same cues with the page so captions also work on a local double-click.
        page = ROOT / "index.html"
        html = page.read_bytes()
        track = b'data:text/vtt;base64,' + base64.b64encode(CAPTIONS.read_bytes())
        updated, count = re.subn(rb'(<track id="scan-captions"[^>]*? src=")[^"]*', rb'\g<1>' + track, html)
        if count != 1:
            raise ValueError("未找到寻窗片的唯一字幕轨")
        if updated != html:
            page.write_bytes(updated)
        rendered.replace(OUTPUT)


if __name__ == "__main__":
    export()
