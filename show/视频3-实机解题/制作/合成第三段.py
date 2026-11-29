"""按工作台录屏的切点排冻结稿原声，并导出带章节、字幕的成片和本地网页字幕。"""

import json
import subprocess
import tempfile
import wave
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
RATE = 32000
FPS = 25
CHAPTERS = [
    ("09", "匿名网格辨认", "09-匿名识别.mp4", 33),
    ("08", "开门碰椅", "08-开门碰椅.mp4", 18),
    ("07", "切球翻底", "07-曲面切球.mp4", 29),
]

# 每行依次是原 MP3 入点、出点、录屏章内入点、冻结旁白中的末句字样。
# 音频在自然语气停顿里切开，素材中的镜头停留保留给观众看回执。
CUES = {
    "09": [
        (0, 1.81, 0, "第三部分："),
        (1.81, 4.22, 1.81, "题目的表现，"),
        (4.22, 9.02, 4.22, "最大的强项，"),
        (9.02, 12.36, 9.02, "类比像素艺术，"),
        (12.36, 14.90, 13.00, "交给ai，"),
        (14.90, 18.12, 16.30, "快速辨认，"),
        (18.12, 21.06, 20.35, "具体结构，"),
        (21.25, 22.62, 24.40, "调单物体截图。"),
    ],
    "08": [
        (0, 2.09, 0, "碰撞题目中，"),
        (2.09, 4.20, 2.60, "扫略大角度，"),
        (4.20, 5.56, 6.10, "作大致估计，"),
        (5.56, 7.24, 8.50, "细分方块，"),
        (7.24, 9.68, 13, "精细角度。"),
    ],
    "07": [
        (0, 2.26, 0, "应对曲面，"),
        (2.26, 4.85, 2.26, "浪费性能，"),
        (4.85, 6.33, 5.42, "内部换大方块，"),
        (6.33, 9.03, 7.60, "曲面信息，"),
        (9.03, 11.13, 12.80, "切割操作时，"),
        (11.13, 13.01, 17.40, "触发细分，"),
        (13.01, 15.30, 20.00, "重新内部递归填充占用，"),
        (15.30, 16.95, 23.40, "表面三角面转换，"),
        (16.95, 18.25, 25.25, "从而填充切口"),
    ],
}


def timecode(seconds):
    ms = round(seconds * 1000)
    return f"{ms//3600000:02}:{ms//60000%60:02}:{ms//1000%60:02}.{ms%1000:03}"


def prepare_mix(directory):
    script = (ROOT / "视频3-旁白初稿.md").read_text(encoding="utf-8-sig")
    narration, = [line[2:] for line in script.splitlines() if line.startswith("> ")]
    total_seconds = sum(chapter[3] for chapter in CHAPTERS)
    output = bytearray(RATE * 2 * total_seconds)
    cursor = 0
    elapsed = 0
    captions = ["WEBVTT", ""]
    for task, _, _, duration in CHAPTERS:
        raw = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(HERE / f"{task}-冻结稿原声.mp3"),
                                       "-ar", str(RATE), "-ac", "1", "-f", "s16le", "-"])
        previous_end = 0
        for src_start, src_end, at, ending in CUES[task]:
            stop = narration.index(ending, cursor) + len(ending)
            phrase = narration[cursor:stop]
            cursor = stop
            end = at + src_end - src_start
            assert at + 1e-6 >= previous_end and end <= duration and round(src_end * RATE) <= len(raw) // 2
            previous_end = end
            piece = raw[2 * round(src_start * RATE):2 * round(src_end * RATE)]
            first_sample = 2 * round((elapsed + at) * RATE)
            output[first_sample:first_sample + len(piece)] = piece
            captions.extend([f"{timecode(elapsed + at)} --> {timecode(elapsed + end)}", phrase, ""])
        elapsed += duration
    assert cursor == len(narration)
    vtt = directory / "captions.vtt"
    vtt.write_text("\n".join(captions) + "\n", encoding="utf-8")
    wav = directory / "narration.wav"
    with wave.open(str(wav), "wb") as writer:
        writer.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        writer.writeframes(output)
    return vtt, wav


def check_source(source, duration):
    report = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=width,height,r_frame_rate,nb_frames", "-of", "json", str(source)])
    stream, = json.loads(report)["streams"]
    actual = (stream["width"], stream["height"], stream["r_frame_rate"], int(stream["nb_frames"]))
    if actual != (1920, 1080, "25/1", duration * FPS):
        raise ValueError(f"请核对素材帧率、时长或尺寸：{source.name}")


def export():
    with tempfile.TemporaryDirectory(dir=HERE) as temp:
        directory = Path(temp)
        captions, wav = prepare_mix(directory)
        cmd = ["ffmpeg", "-v", "error", "-nostdin"]
        metadata = [";FFMETADATA1"]
        elapsed = 0
        for _, title, filename, duration in CHAPTERS:
            source = HERE / filename
            check_source(source, duration)
            cmd.extend(["-threads", "2", "-i", str(source)])
            metadata.extend(["[CHAPTER]", "TIMEBASE=1/1000", f"START={elapsed*1000}",
                             f"END={(elapsed+duration)*1000}", f"title={title}"])
            elapsed += duration
        meta = directory / "chapters.txt"
        meta.write_text("\n".join(metadata) + "\n", encoding="utf-8")
        cmd.extend(["-i", str(wav), "-i", str(captions), "-f", "ffmetadata", "-i", str(meta)])
        clip = HERE / "07-体素裁切实机.mp4"
        check_source(clip, 6)
        cmd.extend(["-threads", "2", "-i", str(clip)])
        # 球体章节 17.40–23.40 秒使用同一赛题模型的实际裁格；随后回到交付件看封口。
        filters = [
            "[0:v]setsar=1,setpts=PTS-STARTPTS[room]",
            "[1:v]setsar=1,setpts=PTS-STARTPTS[door]",
            "[2:v]split=2[before][after]",
            "[before]trim=end_frame=435,setsar=1,setpts=PTS-STARTPTS[sphere]",
            "[6:v]setsar=1,setpts=PTS-STARTPTS[cells]",
            "[after]trim=start_frame=585,setsar=1,setpts=PTS-STARTPTS[cap]",
            "[room][door][sphere][cells][cap]concat=n=5:v=1:a=0[cut]",
            "[cut]subtitles=filename=captions.vtt:original_size=1920x1080:"
            "force_style='FontName=Microsoft YaHei,FontSize=14,Bold=1,PrimaryColour=&H00FFFFFF,"
            "OutlineColour=&H00141A22,BorderStyle=1,Outline=0.95,Shadow=0,Alignment=2,MarginV=10'[out]",
        ]
        staged = directory / "cut.mp4"
        cmd.extend(["-filter_complex_threads", "3", "-filter_complex", ";".join(filters),
                    "-map", "[out]", "-map", "3:a", "-map", "4:s", "-map_chapters", "5",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-threads", "4",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-c:s", "mov_text",
                    "-metadata:s:a:0", "language=zho", "-metadata:s:s:0", "language=zho",
                    "-disposition:s:0", "0", "-movflags", "+faststart", str(staged)])
        subprocess.run(cmd, cwd=directory, check=True)
        captions.replace(HERE / "第三段-冻结旁白.vtt")
        staged.replace(ROOT / "第三段-实机解题.mp4")


if __name__ == "__main__":
    export()
