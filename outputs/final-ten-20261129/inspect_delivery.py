"""Check this run's self-contained task folders and write its Chinese index."""
from collections import Counter
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from urllib.parse import unquote

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
RESULT = ROOT / "result"


def read(path):
    return json.loads(path.read_bytes())


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def database(path):
    return closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True))


def probe(path):
    result = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=codec_name,width,height:format=duration", "-of", "json", str(path)])
    info = json.loads(result)
    assert info["streams"] == [{"codec_name": "h264", "width": 1280, "height": 800}], path
    return float(info["format"]["duration"])


def inspect_inputs(folder, task):
    data = read(folder / "inputs.json")
    source = data["source"]
    sheet = ROOT / source["path"]
    assert digest(sheet) == digest(folder / sheet.name) == source["sha256"]
    start = read(folder / "solver-start.json")
    initial = start["task_brief"]
    assert initial["status"] == "ready" and initial["brief"]["steps"]
    assert initial["task_statement"] == source["statement"].strip()
    assert start["document_id"] == task["document_id"] and start["config"] == task["config"]
    assert start["submit"]["message"] == data["execution_request"]
    assert bool(start["submit"].get("skip_review")) == (task["number"] == 6)
    assert not data["solution_guidance"] and not initial.get("solution_guidance")
    models = [(m["name"], m["sha256"]) for m in initial["planning_scene"]["models"] if m["status"] == "present"]
    assert models == [(a["name"], a["sha256"]) for a in source["attachments"]]
    for a in source["attachments"]:
        model = ROOT / a["path"]
        assert digest(model) == digest(folder / model.relative_to(sheet.parent)) == a["sha256"]
    text = (folder / "首次求解输入.md").read_bytes().decode("utf-8")
    messages = [json.loads(line) for line in (folder / "AI会话与工具调用.jsonl").read_text(encoding="utf-8").splitlines()]
    assert any(m.get("role") == "user" and "\n".join(c.get("text", "") for c in m["content"]) == text
               for m in messages)
    assert any(m.get("role") == "assistant" for m in messages)
    assert any(m["type"] in ("function_call", "custom_tool_call") for m in messages)
    assert read(folder / "brief.json")["brief"] == initial["brief"]
    return source


def inspect_history(folder, task):
    deliveries = read(folder / "deliverables.json")
    agent = read(folder / "agent.json")
    review = read(folder / "verification.json")
    assert review == agent["verification"] and agent["status"] != "running"
    assert (folder / "answer.md").read_text(encoding="utf-8").strip()
    assert all(t["status"] != "running" for t in agent["turns"])
    if task["number"] == 6:
        assert review["status"] == "skipped" and review["skip_review"] and review["rounds"] == []
        preview = read(folder / "成品导出.json")
        assert preview["project"] in {c["file"] for c in deliveries["child_projects"]}
        assert digest(folder / preview["file"]) == preview["sha256"]
    else:
        assert not review.get("skip_review") and review["rounds"]
        assert all(r["checks"] for r in review["rounds"])
    expected = set()
    groups = Counter()
    traces = {t["trace_id"] for t in agent["turns"]}
    for doc, project, meta in [(task["document_id"], folder / "project.angrid", task["project"]),
            *((c["document_id"], folder / c["file"], c) for c in deliveries["child_projects"])]:
        assert digest(project) == meta["sha256"]
        with database(project) as db:
            assert db.execute("PRAGMA quick_check").fetchone() == ("ok",), project
        for row in read(project.parent / "calls.json"):
            expected.add(row["id"])
            if row["trace_id"] in traces:
                groups[doc, row["trace_id"]] += 1
    with database(folder / "回放调用.sqlite3") as db:
        assert db.execute("PRAGMA quick_check").fetchone() == ("ok",)
        assert expected == {row[0] for row in db.execute("SELECT id FROM calls")}
        assert db.execute("SELECT COUNT(*) FROM call_event_chunks").fetchone()[0] > 0
    for item in deliveries["verified_exports"] + deliveries["solver_exports"] + deliveries["solver_files"]:
        if item.get("file"):
            assert digest(folder / item["file"]) == item["sha256"]
    return review, deliveries, groups, len(expected)


def inspect_video(folder, groups):
    path = folder / "回放.mp4"
    duration = probe(path)
    chapters = read(folder / "回放章节.json")
    assert groups == Counter({(c["document_id"], c["trace_id"]): c["calls"] for c in chapters})
    assert len(chapters) == len(groups)
    elapsed = 0
    for i, chapter in enumerate(chapters, 1):
        nav = re.search(r"操作 (?:\d+–)?(\d+) / (\d+)", chapter["timeline_end"])
        assert nav and nav[1] == nav[2] and int(nav[2]) >= chapter["calls"], chapter
        part = HERE / "clips" / folder.name / f"{i:02}.mp4"
        chapter["start_seconds"] = round(elapsed, 3)
        chapter["duration_seconds"] = probe(part)
        elapsed += chapter["duration_seconds"]
    assert abs(elapsed - duration) < 1, (elapsed, duration)
    hashes = subprocess.check_output(["ffmpeg", "-v", "error", "-xerror", "-threads", "2", "-i", str(path),
        "-vf", "fps=1/3,scale=128:80", "-an", "-f", "framemd5", "-"], text=True)
    frames = {line.split(",")[-1].strip() for line in hashes.splitlines() if line and not line.startswith("#")}
    assert len(frames) > 1, path
    (folder / "回放章节.json").write_text(json.dumps(chapters, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return duration


def inspect(task):
    assert task["archived"] and task["execution_status"] == "completed", task["number"]
    folder = RESULT / f"task{task['number']:02}"
    source = inspect_inputs(folder, task)
    review, deliveries, groups, calls = inspect_history(folder, task)
    duration = inspect_video(folder, groups)
    print(folder.name, review["status"], len(review["rounds"]), calls, round(duration), flush=True)
    return task, folder, source, review, deliveries, calls, duration


def index(results):
    passed = sum(review["status"] == "passed" for _, _, _, review, *_ in results)
    inputs = sum(len(source["attachments"]) for _, _, source, *_ in results)
    lines = ["# 十题工程与回放", "",
        f"使用详情版原题并发新建十个工程。已逐件核对 10 份题面及 {inputs} 个原始附件的 SHA-256。参考解法字段均为空。"
        f"九题接受独立验收，{passed} 题通过。第 06 题按要求跳过验收。", "",
        "| 题目 | 工程 | 拆题与求解记录 | 答复与验收 | 工作台回放 |",
        "| --- | --- | --- | --- | --- |"]
    feedback = []
    for task, folder, source, review, deliveries, calls, seconds in results:
        n = task["number"]
        rel = folder.name
        sheet = Path(source["path"]).name
        title = source["statement"].splitlines()[0].lstrip("# ")
        files = [f"[工作台](http://127.0.0.1:5173/project/{task['document_id']}/)", f"[主工程]({rel}/project.angrid)"]
        forks = {c["id"]: c["args"]["name"] for c in read(folder / "calls.json")
                 if c["tool"] in ("branch_project", "create_project") and "name" in c["args"]}
        for i, child in enumerate(deliveries["child_projects"], 1):
            name = re.sub(r"^(?:第\s*\d+\s*题|Q\d+)\s*[· ]*", "", forks.get(child["call"], f"副本 {i}"))
            label = "终态可编辑工程" if n == 6 else name
            files.append(f"[{label}]({rel}/{child['file']})")
        for item in deliveries["verified_exports"]:
            files.append(f"[{item['filename']}](<{rel}/{item['file']}>)")
        if n == 6:
            files.append(f"[终态 GLB]({rel}/成品.glb)")
        rounds = len(review["rounds"])
        status = "跳过 · 0 轮" if n == 6 else f"{'通过' if review['status'] == 'passed' else '未通过'} · {rounds} 轮"
        seconds = round(seconds)
        lines.append(f"| [{title}]({rel}/{sheet}) | {' · '.join(files)} | [拆题]({rel}/brief.json) · "
            f"[启动输入]({rel}/首次求解输入.md) · [会话及调用]({rel}/AI会话与工具调用.jsonl) | [答复]({rel}/answer.md) · "
            f"[{status}]({rel}/verification.json) | [视频 {seconds//60}:{seconds%60:02}]({rel}/回放.mp4) · "
            f"[章节]({rel}/回放章节.json) |")
        if n != 6 and review["status"] != "passed":
            last = review["rounds"][-1]
            feedback += ["", f"### 第 {n:02} 题", ""]
            for c in last["checks"]:
                if c["status"] != "passed":
                    feedback.append(f"- **{c['requirement_id']}** {c['requirement'].rstrip('。')}。{c['reason']}")
                    if c.get("model_reason"):
                        feedback.append("  验收 AI 的原判断为“" + c["model_reason"].rstrip("。") + "”。")
    lines += ["", "## 每题资料", "",
        "- 原始输入在题面、`模型/` 和 `inputs.json`。清单保留原文件名、来源路径和 SHA-256。",
        "- `brief.json` 保存拆题清单，`solver-start.json` 保存提交参数、工程配置和启动时拆题快照，`首次求解输入.md` 保存求解 AI 实际收到的首条任务消息。",
        "- `AI会话与工具调用.jsonl` 保存求解对话、工具请求及返回。`agent.json` 保存工作台事件、轮次和状态。主工程及每个工作副本各有一份 `calls.json`。",
        "- `verification.json` 包含逐轮验收、逐项判定、证据编号和返工意见。第 06 题保留显式跳过记录。",
        "- `回放.mp4` 是工作台快闪回放实录，覆盖有求解调用的主工程和副本，以及实际发生的返工轮次。密集测量操作在视频中抽样展示。各章起始秒数见 `回放章节.json`，完整调用和原始回放事件保存在 `回放调用.sqlite3`。",
        "- 可在 AnGrid 中打开 `.angrid` 文件。第 06 题的终态参数保存在工作副本的 `main/10`，同目录的 `成品导出.json` 记录 GLB 的来源、网格数和摘要。"]
    if feedback:
        lines += ["", "## 未通过项"] + feedback
    document = "\n".join(lines) + "\n"
    for match in re.finditer(r"\]\(([^)]+)\)", document):
        target = unquote(match[1].strip("<>"))
        if "://" not in target:
            assert (RESULT / target).is_file(), target
    (RESULT / "README.md").write_text(document, encoding="utf-8")


if __name__ == "__main__":
    run = read(RESULT / "run.json")
    tasks = run["tasks"]
    if sys.argv[1:]:
        selected = {int(arg) for arg in sys.argv[1:]}
        for task in tasks:
            if task["number"] in selected:
                inspect(task)
    else:
        assert run["all_archived"] and {t["number"] for t in tasks} == set(range(1, 11))
        index([inspect(t) for t in tasks])
