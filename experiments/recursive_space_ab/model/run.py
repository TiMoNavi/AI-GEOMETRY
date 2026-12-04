"""Counterbalanced live Responses API comparison for the Q05 candidate evaluation."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from functools import partial
from hashlib import sha256
import json
from pathlib import Path
import sys
from time import perf_counter

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))
from angrid.agent.config import load_config
from angrid.agent.structured_response import request_json, run_request

CONSTRAINTS = ("identity", "placement", "footprint", "walls", "doors", "supports")
CANDIDATES = ("P1", "P2", "P3")
PROMPT = """你负责评估房间中的三个已摆放好的椅子候选 P1、P2、P3。只评估候选及选优，无需生成新几何或提出修正位置。
距左墙内侧、地板前边界的目标坐标（m）依次为 (0.70,1.62)、(1.60,1.62)、(1.20,2.40)。长度测量容差 0.001 m。
每个房间至少一件家具；整椅形状朝向保持，完整占地均在地板内，所有脚底与地板接触，椅子不得穿墙。完整投影边缘至每个门洞底边的最短平面距离至少 1 m，等号满足。报告全部候选的六组约束，包括已失败候选其余约束的结果。在合格候选中选择相对原位平移最短者，均不合格时返回 null。
请通过工具取得每个结论的原始测量，使用工具返回的证据 id。可在同一轮发出任意多个独立读请求。用 JSON 通信，每轮选择 read 或 submit。两种操作例：
READ_EXAMPLE
{"op":"submit","winner":"P...","rows":[{"candidate":"P...","valid":true,"door_m":[0.0],"checks":{"identity":{"ok":true,"id":"..."},"placement":{"ok":true,"id":"..."},"footprint":{"ok":true,"id":"..."},"walls":{"ok":true,"id":"..."},"doors":{"ok":true,"id":"..."},"supports":{"ok":true,"id":"..."}}}]}
checks 六项分别为家具身份与姿态、目标位置、完整占地、穿墙、门距和逐脚支撑。door_m 必须列出每扇门的实测距离，单位 m。先读证据，再一次提交三个候选的完整结果。"""


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def packets(scene):
    records = {}
    for candidate in CANDIDATES:
        for constraint in CONSTRAINTS:
            data = scene[candidate][constraint]
            digest = sha256(compact([candidate, constraint, data]).encode()).hexdigest()[:12]
            records[candidate, constraint] = {"candidate": candidate, "constraint": constraint,
                                               "id": digest, "measurement": data}
    return records


def get_text(response):
    pieces = [part["text"] for item in response.get("output", []) if item.get("type") == "message"
              for part in item["content"] if part.get("type") == "output_text"]
    return {"id": response.get("id"), "usage": response.get("usage"), "text": "".join(pieces)}


def ask(config, history):
    body = {"model": config.model, "reasoning": {"effort": config.reasoning_effort},
            "input": history, "instructions": "你是几何验证员。每轮只输出一个 JSON 对象。",
            "text": {"format": {"type": "json_object"}}, "store": False, "stream": True}
    return run_request(partial(request_json, parse_response=get_text), config, body, 180, None)


def resolve(records, arm, request):
    if arm == "item" and isinstance(request, list) and len(request) == 2 and all(isinstance(s, str) for s in request):
        row = records.get(tuple(request))
        if row:
            return [row]
    if arm == "bundle" and isinstance(request, str) and request in CANDIDATES:
        return [records[request, key] for key in CONSTRAINTS]
    return []


def evaluate(config, scene, arm, evidence, directory):
    records = packets(evidence[scene])
    form = ('{"op":"read","requests":[["P1","identity"]]}  每个请求传一个候选和一项约束。'
            if arm == "item" else '{"op":"read","requests":["P1"]}  每个请求传一个候选，返回其六项约束。')
    prompt = PROMPT.replace("READ_EXAMPLE", form)
    history = [{"role": "user", "content": prompt}]
    started = perf_counter()
    trace = {"scene": scene, "arm": arm, "model": config.model, "effort": config.reasoning_effort,
             "started_utc": datetime.now(timezone.utc).isoformat(), "prompt": prompt, "responses": [],
             "tool_calls": 0, "invalid_calls": 0, "first_evidence_s": None, "received_ids": []}
    target = directory / f"{scene}-{arm}.json"
    if target.exists():
        raise FileExistsError(target)
    try:
        for _ in range(12):
            before = perf_counter()
            response = ask(config, history)
            trace["responses"].append({**response, "elapsed_s": perf_counter() - before})
            if response["usage"] is None:
                raise ValueError("provider omitted token usage")
            history.append({"role": "assistant", "content": response["text"]})
            try:
                action = json.loads(response["text"])
            except json.JSONDecodeError:
                action = {}
            if isinstance(action, dict) and action.get("op") == "submit":
                trace["final"] = action
                break
            queries = action.get("requests") if isinstance(action, dict) and action.get("op") == "read" else None
            replies = []
            if not isinstance(queries, list) or not queries:
                replies.append({"error": "invalid action or empty requests"})
                trace["invalid_calls"] += 1
            else:
                for query in queries:
                    trace["tool_calls"] += 1
                    values = resolve(records, arm, query)
                    if not values:
                        trace["invalid_calls"] += 1
                        replies.append({"error": "invalid request", "request": query})
                    else:
                        if trace["first_evidence_s"] is None:
                            trace["first_evidence_s"] = perf_counter() - started
                        replies.extend(values)
                        trace["received_ids"].extend(v["id"] for v in values)
            trace["responses"][-1]["tool_return"] = replies
            history.append({"role": "user", "content": compact({"tool_return": replies})})
    except Exception as exc:
        trace["error"] = str(exc)
        raise
    finally:
        trace["elapsed_s"] = perf_counter() - started
        target.write_text(json.dumps(trace, ensure_ascii=False, indent=2), encoding="utf-8")
    print(scene, arm, len(trace["responses"]), trace["tool_calls"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=HERE / "traces")
    parser.add_argument("--scene", choices=("original", "split"))
    parser.add_argument("--arm", choices=("item", "bundle"))
    args = parser.parse_args()
    if bool(args.scene) != bool(args.arm):
        parser.error("--scene and --arm must be passed together")
    config = load_config()
    evidence = json.loads((HERE.parent / "placement/evidence.json").read_bytes())
    args.out.mkdir(parents=True, exist_ok=True)
    groups = [[(args.scene, args.arm)]] if args.scene else [
        [("original", "item"), ("split", "bundle")], [("original", "bundle"), ("split", "item")]]
    with ThreadPoolExecutor(max_workers=2) as pool:
        for group in groups:
            jobs = [pool.submit(evaluate, config, scene, arm, evidence, args.out) for scene, arm in group]
            for job in jobs:
                job.result()
