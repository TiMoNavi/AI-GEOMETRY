"""Replay Q01 through Q04 with the official GLB and the documented methods."""
from pathlib import Path
import json
import re
import sys
from uuid import uuid4

OUT = Path(__file__).resolve().parent
ROOT = OUT.parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".angrid/scheduled-original-20261129"))
import batch

URL = "http://127.0.0.1:5294"
WORKERS = 3
ORIGINAL = ROOT / "outputs/original-ten-20261129-1121"
SOURCE = ROOT / "docs/标准答案/我认为的标准答案.md"
SOURCE_GLB = "3e68e8f299e8600c2aeba39ed44b7f6142fdc14a277001e941d1e2fcb54c76e2"
PREFACE = ("以下是《我认为的标准答案.md》中本题的解题流程，供规划和求解参考。"
           "原题与上文的官方约束规定交付与验收项目。请在本工程实际观察、量取并核验结果。")


def methods(source, key):
    section = re.search(r"^### " + key + r"[^\n]*\n+#### 解题流程\n+(.*?)\n#### 标准答案",
                        source, re.MULTILINE | re.DOTALL)
    if not section:
        raise ValueError("Missing workflow " + key)
    lines = [line for line in section[1].strip().splitlines() if not line.strip().startswith("|")]
    if key == "01":
        lines[3] = ("4. **把投影点定位到格内。** 落在地板范围内的点可用地板叶格地址和格内偏移记录。"
                    "门洞中心采用墙厚中面。若投影在地板范围外，在延伸的地板平面上保留连续坐标。"
                    "不可将其吸附到室内墙面。")
        lines[5] = lines[5].split("原模型约为")[0]
        lines[6] = lines[6].replace("当前题包的房间是单一实例，直接", "若房间是单一实例，可直接").replace(
            "内部 14 个部件随动", "检查内部各部件随动")
    elif key == "02":
        lines[0] = ("1. **先问包围盒已经能算出什么。** 选正方体局部 +X 面，取真实表面的紧包围盒。"
                    "在方体坐标系中，测得半边长 a 后，六个面围成 [−a,a]³。"
                    "每个副本只改球心，验证它位于 (d,0,0)。测得半径 r 后，理想球沿 X 的范围为 [d−r,d+r]，"
                    "核对其沿 Y、Z 的范围是否在侧壁以内。比较球的前后极值与面 x=a 以区分五态。"
                    "球心居中时同时取六面的最小内隙。")
        lines[1] = re.sub(r"已有 GLB 的两处间隙.*?。", "", lines[1])
    elif key == "03":
        lines[0] = lines[0].split("原房间依次为")[0]
        lines[1] = re.sub(r"门洞为 1\.000.*?。", "", lines[1])
        lines[2] = lines[2].split("地板 19.200")[0]
        lines[3] = lines[3].replace("六面确实构成边长 2.500 m 的正方体，直接相乘得 15.625 m³",
                                    "六面确实构成正方体，实测边长后取其三次方").split("原球网格 4.184582")[0]
        lines[4] = lines[4].replace("，约 0.174355 m", "")
    else:
        lines[1] = lines[1].split("在房间平面坐标（向右，向里）中，原模型")[0]
        lines[3] = lines[3].replace("原位用格已能判不足 1 m。", "")
    expected = {"01": 7, "02": 4, "03": 5, "04": 4}
    if len(lines) != expected[key] or any(not line.startswith(f"{i}. ") for i, line in enumerate(lines, 1)):
        raise ValueError("Unexpected workflow layout " + key)
    return "\n".join(lines)


def prepare():
    inputs = {}
    source = SOURCE.read_text(encoding="utf-8")
    for n in range(1, 5):
        key = f"{n:02}"
        old = ORIGINAL / f"task{key}/inputs.json"
        packet = json.loads(old.read_text(encoding="utf-8"))
        attachments = [Path(item["path"]) for item in packet["attachments"]]
        if len(attachments) != 1 or batch.sha(attachments[0]) != SOURCE_GLB or packet["attachments"][0]["sha256"] != SOURCE_GLB:
            raise ValueError("Original GLB digest differs")
        flow = methods(source, key)
        inputs[key] = {"statement": packet["task_statement"], "attachments": attachments,
                       "constraints": f"{packet['task_constraints']}\n\n#### 解题流程\n\n{PREFACE}\n\n{flow}"}
        folder = OUT / f"task{key}"
        folder.mkdir(exist_ok=True)
        provenance = {"source_path": str(SOURCE.relative_to(ROOT)), "source_sha256": batch.sha(SOURCE),
                      "original_input_path": str(old.relative_to(ROOT)), "original_input_sha256": batch.sha(old),
                      "original_packet": packet, "workflow_preface": PREFACE, "workflow_supplied": flow}
        path = folder / "workflow-source.json"
        if path.exists():
            prior = json.loads(path.read_text(encoding="utf-8"))
            if prior["workflow_supplied"] != flow or prior["original_packet"] != packet:
                raise ValueError("Supplied material changed since provisioning")
        else:
            batch.write_json(path, provenance)
    return inputs


def main():
    api = batch.Workbench(URL)
    catalog = api.request("/api/documents")
    expected = ROOT / ".angrid/standard-flow-timeouts-20261129/workbench.sqlite3"
    if Path(catalog["default_document_path"]).resolve() != expected.resolve():
        raise ValueError("Workbench is serving an unexpected document library")
    with batch.exclusive_run(OUT / ".batch.lock"):
        packets = prepare()
        path = OUT / "run.json"
        if not path.exists():
            token = uuid4().hex[:12]
            tasks = [{"number": n, "name": f"{OUT.name} · {n:02} · {token}", "status": "queued",
                      "document_id": None, "execution_status": "not_started", "verification_status": "unverified"}
                     for n in range(1, 5)]
            batch.write_json(path, {"started_utc": batch.stamp(), "url": URL, "run_id": token,
                                    "workers": WORKERS, "tasks": tasks})
        run = batch.Run(OUT, api, packets, WORKERS)
        if [t["number"] for t in run.state["tasks"]] != [1, 2, 3, 4]:
            raise ValueError("Unexpected batch membership")
        batch.START_MESSAGE += "本题所附的解题流程可作操作参考，原题与官方约束决定应完成的项目。"
        return run.run(WORKERS)


if __name__ == "__main__":
    sys.exit(main())
