"""Build the paired experiment report from the current archived workbench records."""
import json
import re
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent
GROUPS = {"flow": "给流程", "independent": "自主拆题"}
LEGACY_PREFIX = "以下为参考解题流程。题目要求和交付物以原题为准。\n\n"
SOLVE = "请根据本工程的原始题面、补充说明和第 1 版拆题清单开始解题。"
NAMES = ["椅子与门窗", "球与方体、椅子接触", "尺寸、面积和体积", "家具摆放", "三个椅位",
         "改宽与圆窗", "网格编辑", "开门扫掠", "匿名房间识别", "三脚三槽对接"]
STATUS = {"product_passed": "通过", "needs_revision": "返工后仍未通过", "failed": "运行失败",
          "planning_error": "拆题失败", "execution_error": "运行异常", "archive_error": "归档异常",
          "timed_out": "超时", "planned": "已拆题", "verifying": "验收中", "revising": "返工中",
          "solving": "求解中", "queued": "排队中", "planning": "拆题中"}


def read(path):
    return json.loads((ROOT / path).read_text(encoding="utf-8"))


def input_manifest(source, guidance, *, legacy=False):
    manifest = {"source": source, "execution_request": SOLVE, "task_constraints": ""}
    if legacy:
        if guidance:
            manifest["task_constraints"] = LEGACY_PREFIX + guidance
    else:
        manifest["solution_guidance"] = guidance
    return manifest


def report():
    runs = {key: read(f"{key}/run.json") for key in GROUPS}
    states = {key: {t["number"]: t for t in run["tasks"]} for key, run in runs.items()}
    done = sum(bool(t.get("archived")) for tasks in states.values() for t in tasks.values())
    counts = {key: Counter() for key in GROUPS}
    rows, issues, configs, ids = [], [], [], []
    checked = 0
    legacy_flow = 0
    for n, name in enumerate(NAMES, 1):
        cells = [f"{n:02} {name}"]
        inputs = []
        for key, label in GROUPS.items():
            base = f"{key}/task{n:02}"
            task = states[key][n]
            status = task["status"]
            inputs.append(read(f"{base}/inputs.json"))
            material = inputs[-1]
            legacy = "solution_guidance" not in material
            guidance = (ROOT / "inputs" / f"flow{n:02}.md").read_text(encoding="utf-8").strip() if key == "flow" else ""
            assert material == input_manifest(material["source"], guidance, legacy=legacy)
            legacy_flow += int(legacy and key == "flow")
            brief = read(f"{base}/brief.json")
            scene = brief["planning_scene"]
            manifest = [(a["name"], a["sha256"]) for a in inputs[-1]["source"]["attachments"]]
            assert [(a["name"], a["sha256"]) for a in scene["models"] if a["status"] == "present"] == manifest
            assert brief["task_constraints"] == inputs[-1]["task_constraints"]
            assert brief.get("solution_guidance", "") == material.get("solution_guidance", "")
            assert brief["task_statement"] == inputs[-1]["source"]["statement"].strip()
            assert task["document_id"] not in ids
            ids.append(task["document_id"])
            configs.append(task["config"])
            project = "http://127.0.0.1:5173/project/" + task["document_id"] + "/"
            text = STATUS.get(status, status)
            if task.get("archived"):
                agent = read(f"{base}/agent.json")
                job = agent.get("verification") or {}
                rounds = job.get("rounds") or []
                text += f"（{len(rounds)} 轮）"
                if status == "product_passed":
                    assert rounds and job["status"] == rounds[-1]["status"] == "passed"
                    counts[key]["passed"] += 1
                    if len(rounds) == 1:
                        counts[key]["first"] += 1
                else:
                    counts[key]["other"] += 1
                    reason = rounds[-1].get("feedback") if rounds else task.get("error")
                    reason = reason or job.get("error") or "查看运行记录"
                    reason = reason.strip().replace("](/project/", "](http://127.0.0.1:5173/project/")
                    reason = reason.replace("](/api/documents/", f"]({runs[key]['url']}/api/documents/")
                    issues.append(f"- **{n:02} {label}**　{reason} [验收记录]({base}/agent.json)")
                text = f"[{text}]({base}/agent.json) · [答复]({base}/answer.md)"
            cells.append(f"{text} · [工程]({project})")
        assert inputs[0]["source"] == inputs[1]["source"] and inputs[0]["execution_request"] == inputs[1]["execution_request"]
        checked += 1
        rows.append("| " + " | ".join(cells) + " |")
    assert all(c == configs[0] for c in configs)
    config = configs[0]
    lines = ["# 十题实跑：给标准流程与自主拆题", "",
             f"{done}/20 个工程已归档。每题每组各运行一次，使用工作台独立验收的最终状态和轮数。两组模型均为 "
             f"`{config['model']}`，推理设置 `{config['reasoning_effort']}`，工具模式 `{config['tool_profile']}`。",
             "", "前后端经重启后，20 个独立工程通过新建工程接口提交题面及 GLB。全部附件按原位导入后拆题，再按第 1 版清单求解。两组交错启动，执行侧最多四个工程并发。首次验收要求补证时，工作台允许一次自动返工。",
             "", f"已逐题核对 {checked} 对题面原文、附件名和 SHA-256、规划快照、解题按钮指令以及模型配置。给流程组额外收到从内部标准答案整理的方法，去除实测答案和实例归属。方法也会随清单传给求解者。自主组补充说明留空。[实际流程输入](inputs/) · [两组拆题思路对照](拆题对照.md)",
             "", "| 组别 | 首轮通过 | 含返工的最终通过 | 已归档且未通过 |", "| --- | ---: | ---: | ---: |"]
    for key, label in GROUPS.items():
        c = counts[key]
        lines.append(f"| {label} | {c['first']} | {c['passed']} | {c['other']} |")
    if legacy_flow:
        lines += ["", f"本批流程组有 {legacy_flow} 题通过“用户补充说明”传入参考流程，独立验收可将其中的文字列为要求。解读通过率时应计入这一差异。"]
    lines += ["", "| 题目 | 给流程 | 自主拆题 |", "| --- | --- | --- |", *rows]
    if issues:
        lines += ["", "## 未通过项目的最后一次反馈", "", *issues]
    lines += ["", "两组各题只有一次采样。通过表示本次工作台验收接受了该工程的答复及证据。逐题原始清单、两轮答复、工具调用、工程快照和交付清单均保存在对应工程目录。"]
    file = ROOT / "README.md"
    body = "\n".join(lines) + "\n"
    for target in re.findall(r"\]\(([^()\s]+)\)", body):
        if not target.startswith("http"):
            assert (ROOT / target).exists(), target
    file.write_text(body, encoding="utf-8")
    print(f"{done}/20 archived, {checked} paired inputs checked")


if __name__ == "__main__":
    report()
