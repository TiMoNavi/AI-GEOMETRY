"""Prepare the supplied house shots and remove the baked-in presentation titles."""
from pathlib import Path
import shutil
import subprocess
import cv2
import numpy as np

project = Path(__file__).resolve().parent
library = project.parents[1] / "视频-开场" / "我的世界的部分，注意删掉前面不用的"
assets = project / "assets"
assets.mkdir(exist_ok=True)
capture = cv2.VideoCapture(str(library / "我的世界_剪去片头.mp4"))
if not capture.isOpened():
    raise RuntimeError("找不到原始《我的世界》成片")
for name in ("grass-top.png", "grass-side.png"):
    shutil.copyfile(library / "第一部分" / name, assets / name)

def frame_at(seconds):
    capture.set(cv2.CAP_PROP_POS_FRAMES, round(seconds * 15))
    ok, frame = capture.read()
    if not ok:
        raise RuntimeError(f"无法读取第 {seconds} 秒")
    return frame

def progress_bar(frame):
    # Only the 2-pixel playback indicator is baked into the lower edge.
    mask = np.zeros(frame.shape[:2], np.uint8)
    mask[694:700, 53:1228] = 255
    return cv2.inpaint(frame, mask, 3, cv2.INPAINT_TELEA)

def title_mask(seconds):
    f = frame_at(seconds)
    m = np.zeros(f.shape[:2], np.uint8)
    m[42:323, 55:462] = (f[42:323,55:462].min(axis=2) > 73) * 255
    return cv2.dilate(m, np.ones((5,5), np.uint8))

masks = [title_mask(t) for t in (5.2, 10.25, 13.78)]
clean = progress_bar(frame_at(18.0))
cv2.imwrite(str(assets / "refined-room.png"), clean)
clip = assets / "refinement.mp4"
cmd = ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24",
       "-s", "1280x720", "-r", "30", "-i", "-", "-an", "-c:v", "libx264",
       "-preset", "fast", "-crf", "16", "-g", "30", "-pix_fmt", "yuv420p",
       "-movflags", "+faststart", str(clip)]
encoder = subprocess.Popen(cmd, stdin=subprocess.PIPE)
# Master seconds, original source seconds. Construction lands at 21s and
# refinement finishes at 31s; the cutaway is held into the matrix dissolve.
timing = [(14.25,2.2),(21,9.4),(26.1,13.25),(30.2,15.3),(31.6,17.6),(33.7,19.7)]
times, source_times = zip(*timing)
last_index = -1
try:
    for i in range(round((33.7-14.25)*30)+1):
        t = float(np.interp(14.25+i/30, times, source_times))
        index = round(t*15)
        if index != last_index:
            f = progress_bar(frame_at(index / 15))
            if t < 15.30:
                m = masks[0 if t < 9.4 else 1 if t < 13.25 else 2]
                f = cv2.inpaint(f, m, 4, cv2.INPAINT_TELEA)
            else:
                f = clean
            last_index = index
        encoder.stdin.write(f.tobytes())
finally:
    encoder.stdin.close()
    capture.release()
if encoder.wait() != 0:
    raise RuntimeError("FFmpeg 写出素材失败")
