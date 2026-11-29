#!/usr/bin/env python3
"""Local static replay server with one ZIP import endpoint."""

from __future__ import annotations

import argparse
import filecmp
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import unquote, urlsplit
import zipfile


HERE = Path(__file__).resolve().parent
EXPERIMENT = HERE.parent
REPLAYS = EXPERIMENT / ".private/scan-replay"
AR005_URL = "/reference/threeui/src/shaders/ar-005-motion/sources/AR-005.html"
AR005_SOURCE = EXPERIMENT.parent / AR005_URL.lstrip("/")
VOXEL_URL = "/reference/什么是体素概念演示/"
VOXEL_SOURCE = (EXPERIMENT.parent.parent / "reference/什么是体素概念演示").resolve()
OFFICE_ZIP = EXPERIMENT / ".private/office-2/source/Office 2.zip"
OFFICE_ROOM = EXPERIMENT / ".private/office-2/converted.json"
MAX_UPLOAD = 512 * 1024 * 1024


class ReplayHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(EXPERIMENT), **kwargs)

    def translate_path(self, path):
        if urlsplit(path).path == AR005_URL:
            return str(AR005_SOURCE)
        decoded = unquote(urlsplit(path).path)
        if decoded.startswith(VOXEL_URL):
            target = (VOXEL_SOURCE / decoded[len(VOXEL_URL):]).resolve()
            if target == VOXEL_SOURCE or VOXEL_SOURCE in target.parents:
                return str(target)
            return str(VOXEL_SOURCE / "__not_found__")
        return super().translate_path(path)

    def end_headers(self):
        # Cache the unchanged, self-contained 50 MB promo between previews.
        path = unquote(urlsplit(self.path).path)
        cache = "private, max-age=3600" if (path == AR005_URL or
                path.startswith(VOXEL_URL + "assets/")) else "no-store"
        self.send_header("Cache-Control", cache)
        super().end_headers()

    def reply(self, code: int, payload: dict):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if urlsplit(self.path).path != "/api/import":
            self.reply(404, {"error": "没有这个导入入口。"})
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            size = 0
        if size <= 0 or size > MAX_UPLOAD:
            self.reply(413, {"error": "请选择不超过 512 MB 的扫描 ZIP。"})
            return
        REPLAYS.mkdir(parents=True, exist_ok=True)
        slug = "upload-" + secrets.token_hex(5)
        output = REPLAYS / slug
        try:
            with tempfile.TemporaryDirectory(prefix="replay-upload-", dir=REPLAYS) as work:
                source = Path(work) / "room.zip"
                with source.open("wb") as target:
                    remaining = size
                    while remaining:
                        block = self.rfile.read(min(1024 * 1024, remaining))
                        if not block:
                            raise ValueError("上传中断，请重新选择 ZIP。")
                        target.write(block)
                        remaining -= len(block)
                if not zipfile.is_zipfile(source):
                    raise ValueError("文件不是有效 ZIP；请导出包含 depth/frames.json 的单房间扫描包。")
                command = [sys.executable, str(HERE / "prepare_replay.py"),
                           "--source", str(source), "--out", str(output)]
                # Reuse the already verified RoomPlan/TSDF only for the exact
                # Office 2 sample, never for another uploaded room.
                if (OFFICE_ZIP.is_file() and OFFICE_ROOM.is_file()
                        and source.stat().st_size == OFFICE_ZIP.stat().st_size
                        and filecmp.cmp(source, OFFICE_ZIP, shallow=False)):
                    command += ["--room-json", str(OFFICE_ROOM)]
                result = subprocess.run(command, capture_output=True, text=True,
                                        timeout=600, check=False)
                if result.returncode:
                    message = (result.stderr or result.stdout).strip().splitlines()
                    raise ValueError(message[-1] if message else "无法解析该扫描 ZIP。")
            self.reply(200, {"scan": slug,
                             "url": "/实验12_扫描过程回放/index.html?scan=" + slug + "&skipIntro=1"})
        except (ValueError, subprocess.TimeoutExpired) as error:
            shutil.rmtree(output, ignore_errors=True)
            self.reply(422, {"error": str(error)})
        except Exception as error:
            shutil.rmtree(output, ignore_errors=True)
            self.reply(500, {"error": "导入失败：" + str(error)})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=5189)
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), ReplayHandler)
    print(f"Replay and ZIP import: http://127.0.0.1:{args.port}/实验12_扫描过程回放/index.html?scan=office-2&skipIntro=1&t=27.5&autoplay=0", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
