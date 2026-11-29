"""查询 MiniMax 中国站系统音色，将文本合成为 MP3。"""

import argparse
import getpass
import json
import os
import sys
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def api_key():
    key = os.environ.get("MINIMAX_API_KEY", "").strip()
    if not key and sys.stdin.isatty():
        key = getpass.getpass("MiniMax 中国站 API Key（输入隐藏）：").strip()
    if not key:
        raise ValueError("请设置 MINIMAX_API_KEY，或在交互式终端内输入密钥。")
    if not key.isascii() or not key.isprintable() or " " in key:
        raise ValueError("API Key 含有无效字符，请重新复制。")
    return key


def post(endpoint, payload):
    key = api_key()
    request = Request("https://api.minimax.cn/v1/" + endpoint,
                      data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                      headers={"Content-Type": "application/json"}, method="POST")
    request.add_unredirected_header("Authorization", "Bearer " + key)
    http_error = ""
    try:
        with urlopen(request, timeout=180) as response:
            raw = response.read()
    except HTTPError as exc:
        with exc:
            raw = exc.read()
        http_error = f"HTTP {exc.code} "

    try:
        result = json.loads(raw)
    except (ValueError, UnicodeError):
        raise ValueError(f"{http_error}MiniMax 返回的内容无法解析为 JSON。") from None
    status = result.get("base_resp") if isinstance(result, dict) else None
    if not isinstance(status, dict) or type(status.get("status_code")) is not int:
        raise ValueError(f"{http_error}MiniMax 响应缺少有效的状态码。")
    if http_error or status["status_code"] != 0:
        detail = str(status.get("status_msg", "")).replace(key, "[已隐藏]")
        raise ValueError(f"{http_error}MiniMax 错误 {status['status_code']} {detail}")
    return result


def list_voices(keyword):
    voices = post("get_voice", {"voice_type": "system"}).get("system_voice")
    if not isinstance(voices, list):
        raise ValueError("MiniMax 响应缺少系统音色列表。")
    matches = []
    for voice in voices:
        if not isinstance(voice, dict) or not isinstance(voice.get("voice_id"), str):
            raise ValueError("MiniMax 响应包含无效的系统音色。")
        voice_id = voice["voice_id"]
        name = voice.get("voice_name") or voice_id
        row = f"{voice_id}\t{name}"
        if keyword.casefold() in row.casefold():
            matches.append(row)
    print("\n".join(matches) if matches else "没有匹配的系统音色。")


def mp3_bytes(result):
    data = result.get("data")
    if not isinstance(data, dict) or data.get("status") != 2:
        raise ValueError("MiniMax 未返回合成完毕的音频。")
    try:
        audio = bytes.fromhex(data["audio"])
    except (KeyError, TypeError, ValueError):
        raise ValueError("MiniMax 音频字段缺失或十六进制编码无效。") from None
    info = result.get("extra_info", {})
    if not isinstance(info, dict) or info.get("audio_size", len(audio)) != len(audio):
        raise ValueError("MiniMax 返回的音频长度与元数据不符。")
    has_frame = len(audio) >= 4 and audio[0] == 0xff and audio[1] & 0xe0 == 0xe0
    has_tag = len(audio) >= 10 and audio.startswith(b"ID3")
    if info.get("audio_format", "mp3") != "mp3" or not (has_frame or has_tag):
        raise ValueError("MiniMax 返回的音频缺少有效的 MP3 文件头。")
    return audio


def speak(args):
    text = args.file.read_text(encoding="utf-8-sig") if args.file else args.text
    if not text.strip() or len(text) >= 10000:
        raise ValueError("请输入非空文案，每次最多合成 9999 个字符。")
    if not args.voice.strip():
        raise ValueError("请指定音色 ID。")
    if not 0.5 <= args.speed <= 2:
        raise ValueError("语速应在 0.5 到 2 之间。")
    if os.path.lexists(args.out):
        raise ValueError(f"输出文件已存在，请选择新文件名：{args.out}")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    audio = mp3_bytes(post("t2a_v2", {
        "model": args.model, "text": text, "stream": False, "output_format": "hex",
        "voice_setting": {"voice_id": args.voice, "speed": args.speed},
        "audio_setting": {"format": "mp3", "sample_rate": 32000, "bitrate": 128000, "channel": 1},
    }))
    output = args.out.open("xb")
    try:
        with output:
            output.write(audio)
    except BaseException:
        args.out.unlink(missing_ok=True)
        raise
    print(f"已保存 {args.out}（{len(audio)} 字节）")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    voices = commands.add_parser("voices", help="按音色 ID 或名称查询官方系统音色")
    voices.add_argument("keyword", nargs="?", default="", help="可选的筛选关键词")
    synth = commands.add_parser("speak", help="生成 MP3 配音")
    synth.add_argument("--voice", required=True, help="MiniMax 音色 ID")
    source = synth.add_mutually_exclusive_group(required=True)
    source.add_argument("--text", help="待合成文案")
    source.add_argument("--file", type=Path, help="UTF-8 文案文件")
    synth.add_argument("--out", required=True, type=Path, help="新 MP3 文件路径")
    synth.add_argument("--speed", default=1.0, type=float, help="语速，范围 0.5 到 2，默认 1")
    synth.add_argument("--model", choices=("speech-2.8-hd", "speech-2.8-turbo"), default="speech-2.8-hd")
    args = parser.parse_args()
    try:
        if args.command == "voices":
            list_voices(args.keyword)
        else:
            speak(args)
    except (ValueError, OSError, HTTPException, EOFError) as exc:
        parser.exit(1, f"错误：{exc}\n")


if __name__ == "__main__":
    main()
