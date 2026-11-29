"""Generate task briefs from Markdown packages through the new-project HTTP interface.

Run from the repository root with python -m experiments.contest.plan_task_packages 1 2 3.
"""

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep
from urllib.parse import unquote
from urllib.request import Request, urlopen

from angrid.geometry.assets.source_mesh import prepare_importer_runtime
from angrid.transport.server import create_server


ROOT = Path(__file__).resolve().parents[2]
PACKAGES = ROOT / "competition/比赛制作题目和文件路径描述"
MODEL_LINK = re.compile(r"\[[^\]\n]*\]\((?:<([^>\n]+\.glb)>|([^()\n]+\.glb))\)", re.IGNORECASE)


def read_package(number):
    sheet = PACKAGES / f"题{number:02}.md"
    content = sheet.read_bytes()
    statement = content.decode("utf-8-sig")
    paths = []
    for match in MODEL_LINK.finditer(statement):
        link = Path(unquote(match.group(1) or match.group(2)))
        path = ((ROOT if link.parts[:1] == ("competition",) else sheet.parent) / link).resolve(strict=True)
        if path not in paths:
            paths.append(path)
    if not paths:
        raise ValueError(f"{sheet.name} 缺少 GLB 的 Markdown 链接")
    files = []
    manifest = []
    for path in paths:
        data = path.read_bytes()
        manifest.append({"name": path.name, "path": path.relative_to(ROOT).as_posix(),
                         "sha256": sha256(data).hexdigest(), "bytes": len(data)})
        files.append({"name": path.name, "data_url": "data:model/gltf-binary;base64," + base64.b64encode(data).decode()})
    return {"number": number, "path": sheet.relative_to(ROOT).as_posix(), "sha256": sha256(content).hexdigest(),
            "statement": statement, "attachments": manifest}, files


def request(base, path, payload=None):
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode()
    query = Request(base + path, data, headers={"Content-Type": "application/json"})
    with urlopen(query, timeout=180) as response:
        return json.load(response)


def plan(package, base, output, constraints):
    source, files = package
    number = source["number"]
    start = monotonic()
    timestamp = datetime.now(timezone.utc).isoformat()
    response = request(base, "/api/documents", {"name": f"题{number:02} 拆题", "task_statement": source["statement"],
                                               "task_constraints": constraints, "task_attachments": files})
    document = response["document"]["id"]
    url = "/api/documents/" + document
    previous = None
    while True:
        state = request(base, url + "/task-brief")
        progress = state.get("planning_progress", {})
        marker = (state["status"], tuple(progress.get("completed_segments", [])))
        if marker != previous:
            print(f"task{number:02} {document} {marker}", flush=True)
            previous = marker
        if state["status"] in ("ready", "failed"):
            break
        sleep(1)
    elapsed = round(monotonic() - start, 3)
    agent = request(base, url + "/agent")
    solver_turns = len(agent["turns"])
    if solver_turns or agent.get("verification"):
        raise RuntimeError(f"题{number:02} 出现意外的解题或验收记录")
    record = {"task": number, "started_at": timestamp, "elapsed_s": elapsed, "document_id": document,
              "source": source, "task_constraints": constraints, "model": agent["model"],
              "reasoning_effort": agent.get("reasoning_effort"),
              "tool_profile": agent.get("tool_profile"), "project_settings": agent["project_settings"],
              "status": state["status"], "error": state.get("error"), "brief_version": state["brief_version"],
              "planning_scene": state.get("planning_scene"), "planning_progress": {
                  "completed_segments": progress.get("completed_segments", []), "requests": progress.get("requests", [])},
              "brief": state.get("brief"), "solver_turns": solver_turns, "verification_rounds": 0}
    target = output / f"task{number:02}.json"
    temp = target.with_suffix(".tmp")
    temp.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp.replace(target)
    return record["status"] == "ready"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tasks", nargs="*", type=int, default=[1, 2, 3], help="题号，默认 1 2 3")
    parser.add_argument("--constraints", default="", help="在工程的补充限制栏提交的原文")
    parser.add_argument("--output", type=Path, default=ROOT / "outputs/task-package-plans")
    args = parser.parse_args()
    packages = [read_package(n) for n in dict.fromkeys(args.tasks)]
    args.output.mkdir(parents=True, exist_ok=True)
    prepare_importer_runtime()
    with TemporaryDirectory(prefix="angrid-task-package-plans-") as folder:
        with create_server(db_path=Path(folder) / "work.sqlite") as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                base = f"http://127.0.0.1:{server.server_port}"
                with ThreadPoolExecutor(max_workers=3) as pool:
                    futures = [pool.submit(plan, package, base, args.output, args.constraints) for package in packages]
                    results = [future.result() for future in futures]
            finally:
                server.shutdown()
                thread.join()
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
