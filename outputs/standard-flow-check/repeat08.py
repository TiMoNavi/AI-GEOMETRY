"""A fresh normal-entry blind run on a temporary workbench serving the corrected solver."""
import json
from pathlib import Path
from threading import Thread
from time import sleep

from angrid.transport.server import create_server
from experiments.contest.plan_task_packages import read_package, request


def write(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def main():
    packet = Path(__file__).parent / "task08/input.json"
    original = json.loads(packet.read_text(encoding="utf-8"))
    dest = packet.parent / "fresh-run"
    dest.mkdir(exist_ok=True)
    _, files = read_package(8)
    with create_server() as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{server.server_port}"
            project = request(base, "/api/documents", {"name": "标准流程复测 Q08", "task_statement": original["statement"],
                              "task_constraints": original["constraints"], "task_attachments": files})
            doc = project["document"]["id"]
            route = "/api/documents/" + doc
            print(doc, server.server_port, flush=True)
            while (brief := request(base, route + "/task-brief"))["status"] not in ("ready", "failed"):
                sleep(5)
            assert brief["status"] == "ready", brief.get("error")
            write(dest / "brief.json", brief)
            request(base, route + "/agent", {"message": "请按本题和所给步骤实际完成求解，提交工程证据供独立验收。",
                                              "expected_version": brief["brief_version"]})
            while (agent := request(base, route + "/agent"))["status"] == "running":
                sleep(5)
            write(dest / "agent.json", agent)
            pending = [doc]
            receipts = {}
            while pending:
                project = pending.pop()
                rows = request(base, "/api/documents/" + project + "/calls?order=asc&limit=100")["calls"]
                pending.extend(r["result"]["document"]["id"] for r in rows if r["tool"] == "branch_project"
                               and r["status"] == "ok")
                receipts[project] = [{k: r[k] for k in ("id", "tool", "status", "args", "result")} for r in rows]
            write(dest / "calls.json", receipts)
            print(agent["task_outcome"], flush=True)
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    main()
