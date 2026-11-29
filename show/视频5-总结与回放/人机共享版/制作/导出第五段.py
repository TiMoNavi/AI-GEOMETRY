"""以 25 fps 合成第五段。依赖 FFmpeg、OpenCV、Pillow、NumPy。"""

from pathlib import Path
import os
import subprocess
import tempfile

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont


HERE = Path(__file__).resolve().parent
VERSION = HERE.parent
EPISODE = VERSION.parent
SHOW = EPISODE.parent
PREVIOUS = SHOW / "视频4-剪枝优化"
RATES = 25
SIZE = (1920, 1080)
OUTPUT = EPISODE / "第五段-人机共享与复现.mp4"
SCORE = SHOW.parent / "outputs/replay-video/镜头D-固定输入十题独立复测.mp4"
WINDOW = PREVIOUS / "实测/安格圆窗实机回放.mp4"


def ffmpeg(arguments, cwd):
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", *map(str, arguments)], cwd=cwd, check=True)


def encode_frames(path, frames):
    args = ["ffmpeg", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24",
            "-s", "1920x1080", "-r", str(RATES), "-i", "-", "-an", "-c:v", "libx264",
            "-threads", "4", "-preset", "veryfast", "-crf", "15", "-pix_fmt", "yuv420p", str(path)]
    with subprocess.Popen(args, stdin=subprocess.PIPE) as encoder:
        try:
            for frame in frames:
                encoder.stdin.write(np.ascontiguousarray(frame).tobytes())
        finally:
            encoder.stdin.close()
        if encoder.wait():
            raise RuntimeError(f"未能写入 {path.name}")


class Footage:
    def __init__(self, path):
        self.cap = cv2.VideoCapture(str(path))
        if not self.cap.isOpened():
            raise OSError(path)
        self.fps = self.cap.get(cv2.CAP_PROP_FPS)
        self.last = -1
        self.image = None

    def at(self, time):
        index = round(time * self.fps)
        if index == self.last:
            return self.image
        if index != self.last + 1:
            self.cap.set(cv2.CAP_PROP_POS_FRAMES, index)
        ok, frame = self.cap.read()
        if not ok:
            raise ValueError(f"无法读取素材第 {index} 帧")
        self.image = frame
        self.last = index
        return frame


def ease(x):
    x = float(np.clip(x, 0, 1))
    return x*x*(3-2*x)


def ending():
    # This arrangement keeps both the code and the URL in the same pixels for 12 s.
    base = Image.open(VERSION / "片尾扫码终帧.png").convert("RGB")
    fonts = Path(os.environ["WINDIR"]) / "Fonts"
    regular = ImageFont.truetype(str(fonts / "msyh.ttc"), 32)
    url_font = ImageFont.truetype(str(fonts / "msyhbd.ttc"), 32)
    draw = ImageDraw.Draw(base)
    draw.rectangle((115, 246, 1180, 338), fill="#101820")
    # 保留微信原图的渐变、点阵和中央图标，四周留出白色静区。
    artwork = Image.open(EPISODE / "微信二维码.png").convert("RGB")
    artwork.thumbnail((594, 606), Image.Resampling.LANCZOS)
    draw.rounded_rectangle((1218, 210, 1862, 854), radius=20, fill="white")
    base.paste(artwork, (1540 - artwork.width // 2, 532 - artwork.height // 2))
    draw.text((1540, 156), "github.com/TiMoNavi/AI-GEOMETRY", font=url_font,
              fill="#eff5f5", anchor="mm")
    stages = ["Codex 安装 Skill", "MCP 调用工作流", "自动可视化回放"]
    backgrounds = []
    for stage in range(3):
        layout = base.copy()
        g = ImageDraw.Draw(layout)
        for i, (x, label) in enumerate(zip((130, 485, 860), stages)):
            g.text((x, 264), label, font=regular, fill="#9ae4d7" if i <= stage else "#7c8c9c")
            if i < 2:
                g.text((x + 284, 260), "→", font=regular, fill="#56787c")
        backgrounds.append(cv2.cvtColor(np.asarray(layout), cv2.COLOR_RGB2BGR))
    room, results = Footage(WINDOW), Footage(SCORE)
    rect = (114, 359, 1060, 596)
    still = backgrounds[-1].copy()
    original = cv2.cvtColor(np.asarray(Image.open(VERSION / "片尾扫码终帧.png").convert("RGB")), cv2.COLOR_RGB2BGR)
    x, y, w, h = rect
    still[y:y+h, x:x+w] = original[y:y+h, x:x+w]
    try:
        for n in range(15*RATES):
            t = n / RATES
            if t < 3:
                # 收拢十题全景，到第 46 秒时二维码在其最终位置完全显露。
                p = ease((t-2.42)/.54)
                if p == 0:
                    yield cv2.resize(results.at(.5+t), SIZE, interpolation=cv2.INTER_AREA)
                    continue
                canvas = backgrounds[0].copy()
                xa, ya = round(x*p), round(y*p)
                wa, ha = round(1920+(w-1920)*p), round(1080+(h-1080)*p)
                canvas[ya:ya+ha, xa:xa+wa] = cv2.resize(results.at(.5+t), (wa,ha))
                yield canvas
                continue
            if t >= 11.72:
                yield still
                continue
            stage = 0 if t < 3.87 else 1 if t < 6.46 else 2
            canvas = backgrounds[stage].copy()
            # The submitted workbench clip shows the actual history clicks.
            sample = max(0, min(15.76, (t-5.45)*4))
            picture = cv2.resize(room.at(sample), (w,h), interpolation=cv2.INTER_AREA)
            if t < 3.35:
                overview = cv2.resize(results.at(3.5), (w,h))
                alpha = ease((t-3)/.35)
                picture = cv2.addWeighted(overview,1-alpha,picture,alpha,0)
            canvas[y:y+h, x:x+w] = picture
            if t > 10.8:
                alpha = ease((t-10.8)/.9)
                canvas[y:y+h,x:x+w] = cv2.addWeighted(picture,1-alpha,still[y:y+h,x:x+w],alpha,0)
            yield canvas
    finally:
        room.cap.release()
        results.cap.release()


def seconds(clock):
    h, m, s = clock.split(":")
    return float(h)*3600 + float(m)*60 + float(s)


def ass_time(time):
    cs = round(time*100)
    return f"{cs//360000}:{cs//6000%60:02}:{cs//100%60:02}.{cs%100:02}"


def write_ass(path):
    header = """[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080
ScaledBorderAndShadow: yes
WrapStyle: 2
[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: CC,Microsoft YaHei,52,&H00FFFFFF,&H00FFFFFF,&H00202122,&H70000000,-1,0,0,0,100,100,0,0,1,3,1,2,50,50,22,1
Style: Trace,Microsoft YaHei,38,&H00ECECE8,&H00FFFFFF,&H00181920,&H00000000,-1,0,0,0,100,100,0,0,1,2,1,8,0,0,26,1
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events = []
    def event(start, end, style, line):
        events.append(f"Dialogue: 0,{ass_time(start)},{ass_time(end)},{style},,0,0,0,,{line}")
    cues = (HERE / "第五段-中文字幕.vtt").read_text(encoding="utf-8").strip().split("\n\n")[1:]
    for cue in cues:
        timing, line = cue.split("\n", 1)
        start, end = map(seconds, timing.split(" --> "))
        event(start, end, "CC", line)
    event(36.04, 40.24, "Trace", "历史回执复现")
    event(40.24, 43, "Trace", "历史回执复现   /   25,881 次节点访问")
    path.write_text(header + "\n".join(events) + "\n", encoding="utf-8-sig")


def render():
    with tempfile.TemporaryDirectory(prefix="mix-", dir=HERE) as folder:
        tmp = Path(folder)
        encode_frames(tmp/"end.mp4", ending())
        write_ass(tmp/"subtitles.ass")
        cuts = [
            (HERE/"开场-对照表与点阵.mp4", 0, 10, 250),
            (SHOW/"视频3-实机解题/制作/09-匿名识别.mp4", 8, 13.8, 51),
            (WINDOW, 8.72, 9.64, 24),
            (HERE/"端侧预览与历史回放.mp4", 0, 8, 200),
            (HERE/"架构与交互路线.mp4", 0, 15, 375),
            (PREVIOUS/"墙面遍历退化.mp4", 13.5, 18, 175),
            (tmp/"end.mp4", 0, 15, 375),
        ]
        assert sum(cut[-1] for cut in cuts) == 1450
        names = []
        for i, (file, start, end, frames) in enumerate(cuts):
            name = f"shot-{i}.mp4"
            ratio = frames / RATES / (end-start)
            filters = (f"setpts=(PTS-STARTPTS)*{ratio:.9f},fps=25,"
                       "scale=1920:1080:flags=lanczos,setsar=1,tpad=stop_mode=clone:stop_duration=0.5")
            ffmpeg(["-ss",start,"-t",end-start,"-i",file,"-an","-vf",filters,
                    "-frames:v",frames,"-c:v","libx264","-threads",4,"-preset","veryfast",
                    "-crf",15,"-pix_fmt","yuv420p",name],tmp)
            names.append(f"file '{name}'")
        (tmp/"shots.txt").write_text("\n".join(names)+"\n",encoding="ascii")
        ffmpeg(["-f","concat","-safe",0,"-i","shots.txt","-i",HERE/"第五段-电台男主播.wav",
                "-map","0:v","-map","1:a","-vf","ass=subtitles.ass","-r",25,"-c:v","libx264",
                "-threads",6,"-crf",16,"-preset","veryfast","-pix_fmt","yuv420p","-c:a","aac",
                "-b:a","128k","-movflags","+faststart","film.mp4"],tmp)
        (tmp/"film.mp4").replace(OUTPUT)


if __name__ == "__main__":
    render()
