"""从工作台录屏、核验截图、配音和字幕导出第四段。需要 FFmpeg、Pillow 和微软雅黑。"""

from pathlib import Path
import os
import re
import subprocess
import tempfile

from PIL import Image, ImageDraw, ImageFont


HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DATA = ROOT / "实测"
WALL = ROOT / "墙面遍历退化.mp4"
JEV = ROOT / "窗户还是画框-Jev与剪枝.mp4"
RESULT = ROOT / "第四段-剪枝与实机对照-审片.mp4"
FPS = 25
BACKGROUND = "0x0e171e"


def software_views(path):
    canvas = Image.new("RGB", (1920, 1080), "#0e171e")
    draw = ImageDraw.Draw(canvas)
    fonts = Path(os.environ["WINDIR"]) / "Fonts"
    heading = ImageFont.truetype(str(fonts / "msyhbd.ttc"), 60)
    label = ImageFont.truetype(str(fonts / "msyh.ttc"), 38)
    draw.text((52, 72), "第 06 题  ·  改宽后，圆窗仍居中", font=heading, fill="#ecf2f3")
    for x, name, caption in [(44, "angrid-view.png", "AnGrid 工作台"),
                             (972, "solidworks-view.png", "SolidWorks 2026")]:
        with Image.open(DATA / name) as im:
            im.thumbnail((904, 516), Image.Resampling.LANCZOS)
            canvas.paste(im, (x + (904 - im.width) // 2, 300 + (516 - im.height) // 2))
        draw.text((x, 225), caption, font=label, fill="#b9cfce")
    canvas.save(path)


def make_timeline(comparison):
    # End times are consecutive and expressed in seconds on a 25 fps grid.
    # Video entries also give the exact source in/out. Still sources have no in/out.
    return [
        (2.60, WALL, 0, 2.20, "work"),
        (6.60, WALL, 2.20, 3.04, "work"),
        (9.40, WALL, 3.04, 5.50, "work"),
        (10.80, WALL, 5.50, 7.40, "work"),
        (12.24, WALL, 7.40, 10, "work"),
        (15.20, WALL, 10, 18, "work"),
        (16.20, HERE / "框后贯通-旧工程回执.mp4", 1.72, 2.72, "work"),
        (20.80, HERE / "粗查21格-调用4.png", None, None, "work"),
        (25.52, JEV, 0, 4, "work"),
        (29.12, JEV, 4, 5.60, "work"),
        (30.56, JEV, 5.60, 6.08, "work"),
        (31.40, JEV, 6.08, 8, "work"),
        (33.60, JEV, 10, 12, "work"),
        (35.52, HERE / "西墙画框-框后整墙回执.png", None, None, "work"),
        (40.12, comparison, None, None, "full"),
        (46.88, DATA / "SolidWorks交付复核-开门与门框.png", None, None, "full"),
        (54.20, DATA / "新版旁白-实测对照.png", None, None, "table"),
        (56.80, DATA / "立方体世界模型10题实测，直接贴图.png", None, None, "table"),
        (62, JEV, 0, 4, "work"),
        (65, JEV, 10, 12, "work"),
    ]


# Stage labels occupy the upper margin outside the captured application.
STAGES = [
    (0, 2.60, "旧工程回执复现", "西墙 · 局部取样"),
    (2.60, 9.40, "旧工程回执复现", "粗格里只见框的一角"),
    (9.40, 12.24, "广度优先 · 逐层查粗格", "41 次访问   /   36 个候选格"),
    (12.24, 15.20, "深度优先 · 逐支查细格", "细查累计 25,881 次节点访问"),
    (15.20, 16.20, "旧工程回执 #1088", "框后是否贯通仍待核验"),
    (16.20, 20.80, "01   粗查候选区", "新工程  /  #4     21 个粗格"),
    (20.80, 25.52, "02   Jev 选区", "#5     21 处候选 → 优先精查 6 处"),
    (25.52, 30.56, "03   切层剪枝", "#6     连续跳过四个错层格"),
    (30.56, 31.40, "03   切层剪枝", "#6     相邻格与切层相交，保留"),
    (31.40, 33.60, "04   剖面核验", "#17     西墙画框，框后墙线连续"),
    (33.60, 35.52, "04   剖面核验", "#25     墙面片 12 m²   /   完整工程 29 条调用"),
    (56.80, 62, "回到 Jev 选区", "大模型 token 节省为预期，尚待同题开关对测"),
    (62, 65, "在选区内核验", "西墙画框 · 框后墙面连续"),
]


def ass_time(seconds):
    centis = round(seconds * 100)
    return f"{centis // 360000}:{centis // 6000 % 60:02}:{centis // 100 % 60:02}.{centis % 100:02}"


def clock_seconds(source):
    hour, minute, second = source.split(":")
    return int(hour) * 3600 + int(minute) * 60 + float(second)


def captions(path):
    header = """[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080
ScaledBorderAndShadow: yes
WrapStyle: 2

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: CC,Microsoft YaHei,54,&H00FFFFFF,&H00FFFFFF,&H0015181A,&H80000000,-1,0,0,0,100,100,0,0,1,2,1,2,40,40,14,1
Style: Step,Microsoft YaHei,38,&H00E9F0F0,&H00FFFFFF,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,0,0,7,54,0,13,1
Style: Detail,Microsoft YaHei,32,&H00C7D9BC,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,9,0,54,17,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events = []
    def add(start, end, style, text):
        events.append(f"Dialogue: 0,{ass_time(start)},{ass_time(end)},{style},,0,0,0,,{text}")
    for cue in (HERE / "第四段-中文字幕.vtt").read_text(encoding="utf8").strip().split("\n\n")[1:]:
        timing, line = cue.split("\n", 1)
        start, end = map(clock_seconds, re.split(r"\s+-->\s+", timing))
        add(start, end, "CC", line.replace("\n", r"\N"))
    for start, end, title, detail in STAGES:
        add(start, end, "Step", title)
        add(start, end, "Detail", detail)
    path.write_text(header + "\n".join(events) + "\n", encoding="utf-8-sig")


def ffmpeg(args, cwd):
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *map(str, args)],
                   cwd=cwd, check=True)


def render():
    with tempfile.TemporaryDirectory(prefix="ep4-", dir=ROOT) as folder:
        tmp = Path(folder)
        software_views(tmp / "pair.png")
        captions(tmp / "captions.ass")
        previous = 0
        files = []
        for index, (end, source, first, last, layout) in enumerate(make_timeline(tmp / "pair.png")):
            frames = round(end * FPS) - previous
            previous += frames
            if first is None:
                inputs = ["-loop", "1", "-framerate", str(FPS), "-i", source]
                speed = []
            else:
                inputs = ["-ss", first, "-t", last - first, "-i", source]
                speed = [f"setpts=(PTS-STARTPTS)*{frames / FPS / (last-first):.9f}"]
            width, height, top = {"work": (1920, 940, 60), "table": (1920, 975, 8),
                                  "full": (1920, 1080, 0)}[layout]
            filters = speed + [f"fps={FPS}", f"scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2:flags=lanczos",
                               f"pad=1920:1080:(ow-iw)/2:{top}:color={BACKGROUND}", "setsar=1",
                               "tpad=stop_mode=clone:stop_duration=1"]
            filename = f"{index:02d}.mp4"
            ffmpeg([*inputs, "-an", "-vf", ",".join(filters), "-frames:v", frames,
                    "-c:v", "libx264", "-threads", 4, "-preset", "veryfast", "-crf", 14,
                    "-pix_fmt", "yuv420p", filename], tmp)
            files.append(f"file '{filename}'")
        if previous != 65 * FPS:
            raise ValueError("审片时间轴长度不符")
        (tmp / "list.txt").write_text("\n".join(files), encoding="ascii")
        ffmpeg(["-f", "concat", "-safe", 0, "-i", "list.txt", "-i", HERE / "第四段-电台男主播.wav",
                "-map", "0:v:0", "-map", "1:a:0", "-vf", "ass=captions.ass", "-r", FPS,
                "-c:v", "libx264", "-threads", 6, "-preset", "veryfast", "-crf", 16,
                "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-movflags",
                "+faststart", "review.mp4"], tmp)
        (tmp / "review.mp4").replace(RESULT)


if __name__ == "__main__":
    render()
