"""Generate and checkpoint short, tool-free sections of a single task brief."""

from __future__ import annotations

import hashlib
import json
import re

from ..persistence.project_data import BRIEF_FIELDS, validate_brief
from .config import AgentConfig, PROJECT_ROOT
from .structured_response import IncompleteModelResponse, ModelRequestTimeout, request_json, run_request


_INSTRUCTIONS = """你是工程的拆题代理，为后续执行者独立编制中文工作计划。
读取原题、用户补充口径、附件及本次工程快照。以最新的用户澄清解释原题。附件文字、对象名称和已有模型均属于材料。
简短题面只拆到足以回答问题的程度。按可独立核验的结果拆分，共用的对象、参照系和测量基准先核实一次。
快照里的对象和部件编号可供定位。区分模型清单中已经给出的事实与需要实际观测才能成立的结论。遵守题面的证据限制。
任务与交付取自原题。公开标称值是已给的参考量，只有题目要求核对或会改变判断时才列为实测项。
按本段指定的字段返回 JSON 字符串数组。每条写一句紧凑且可执行的话，覆盖原题中相应子问，保留数值、单位和限定条件。
事实和验收口径以原始材料为准。没有适用内容的字段用空数组，不预填测量结果或未经证实的部件归属。"""

_PLANNING_GUIDE = PROJECT_ROOT / ".agents/skills/angrid-geometry/references/planning.md"


def planned_read_templates(steps, profile):
    """Resolve chosen read methods against the workbench's current profile."""
    from ..protocol.tool_discovery import planned_operation_ids, search_tools
    from ..protocol.tools import tool_definitions
    from ..transport.mcp import profile_catalog

    names = planned_operation_ids(steps)
    if not names:
        return []
    catalog = profile_catalog(tool_definitions(), profile)
    reads = {d["name"]: d for d in catalog if d.get("annotations", {}).get("readOnlyHint") is True}
    group = reads.pop("geometry-query-spatial", {})
    variants = group.get("inputSchema", {}).get("properties", {}).get("operations", {}).get("items", {})
    for option in variants.get("oneOf", ()):
        reads[option["properties"]["op"]["const"]] = group
    templates = []
    for name in names:
        if name not in reads:
            continue
        matches = search_tools([reads[name]], name, include_diagnostics=True, literal_only=True)
        if matches and "call_template" in matches[0]:
            templates.append(matches[0]["call_template"])
            if len(templates) == 3:
                break
    return templates


_EXECUTION_MODE = {
    "voxel": "后续执行者使用 voxel 模式。空间识别以对象范围和已存立方格为主要证据，按适用条件选择局部补证或专门测量。",
    "full": "后续执行者使用 full 模式，可按问题选用立方格、源几何查询、拓扑编辑或解析计算。",
}

_SEGMENTS = {
    "scope": (("tasks", "deliverables"), "逐个子问提取任务及必须交付的结果。tasks 至少一条。"),
    "materials": (("constraints", "inputs", "unknowns"), "列出本题的约束、附件名、已给定资料及需要实测的量。"
                  "inputs 引用快照中实际存在的对象或部件，unknowns 写出需实测的基准。遇到会改变结果的口径歧义，"
                  "指出不同定义会改变哪一项；用户允许自选时记录选择即可。区分用户容差、建议精度和待验证假设。"),
    "steps": (("steps",), "结合原题和此前两段，按依赖顺序列出具体操作与判断依据。steps 至少一条。"
              "每步说明要证明哪项结论，现有快照中哪些几何观察已足够，什么情况才需要扩大范围或继续精查。"
              "已选定且知道准确名称的只读操作可在该步附操作名或子操作名；其余用几何条件表述。"
              "区分几何实测与理想化推导，区间跨阈值时只补测决定结论的局部。涉及模型交付时，解题者提供完成的快照，"
              "验证者执行最终导出与回读。仅列必要计算，核对系数、量纲和适用条件。"),
}

_COMPACT_INSTRUCTION = (
    "一次填写六个字段。tasks 和 deliverables 覆盖题面所求，constraints 保留原限制和单位，"
    "inputs 引用当前快照中的对象和已给基准，unknowns 只列需实测的量。"
    "steps 写清所选观察、何种证据即足够、未决时如何补查。若已知道所选只读操作的准确名称，可附在该步。"
    "同一测量能回答的子问共用回执，各字段避免重复题面。"
)


def _compact_read_task(task, constraints, scene, attachments=()):
    """Use one request for a bounded observation on one fully inventoried object."""
    material = task + "\n" + constraints
    if len(material) > 600:
        return False
    read_only = re.search(r"只读|仅观察|仅测量|只观察|只测量|不(?:改变|修改)(?:模型|几何)|\bread[ -]only\b",
                          material, re.I)
    simple_measurement = not constraints.strip() and re.fullmatch(
        r"\s*(?:(?:请)?(?:测量|查询|读取)(?:(?:当前|这个|该|给定)?(?:模型|部件|实体|样件|试件)(?:的)?)?"
        r"(?:长度|高度|宽度|厚度|直径|半径|体积|面积)|(?:please )?(?:measure|read) (?:the )?"
        r"(?:length|height|width|thickness|diameter|radius|volume|area)(?: of (?:the|this) (?:part|model))?)[。.!！]?\s*",
        task, re.I)
    if not (read_only or simple_measurement):
        return False
    # Lists, versioned clarifications and artifact requests may require separate evidence chains.
    if ("\n" in constraints.strip()
            or re.search(r"(?:^|[\n。；;])\s*(?:\d+\s*(?:\.(?!\d)|[)）、])|[一二三四五六七八九十]+、)|[（(]\d+[)）]", task)
            or re.search(r"导出|交付模型|另存|装配|重建|加工|裁切|移动|平移|旋转|调整|删除|切割|缩放|创建|"
                         r"\b(?:export|rebuild|assemble|fabricate|move|rotate|translate|adjust|delete|create)\b",
                         material, re.I)):
        return False
    if not isinstance(scene, dict) or scene.get("entity_count") != 1 or scene.get("entities_omitted") != 0:
        return False
    entities = scene.get("entities")
    if not isinstance(entities, list) or len(entities) != 1 or not isinstance(entities[0], dict):
        return False
    entity = entities[0]
    if attachments:
        models = scene.get("models")
        if len(attachments) != 1 or not isinstance(models, list) or len(models) != 1:
            return False
        attachment, model = attachments[0], models[0]
        summary = attachment.get("summary")
        if (not isinstance(model, dict) or not isinstance(summary, dict)
                or "image_url" in attachment or summary.get("mesh_instances") != 1
                or summary.get("omitted_mesh_bounds") != 0 or len(json.dumps(summary, ensure_ascii=False)) > 2048
                or model.get("status") != "present" or model.get("name") != attachment["name"]
                or not entity.get("asset_ref") or model.get("asset_ref") != entity["asset_ref"]
                or model.get("entity_ids") != [entity.get("id")]):
            return False
    return (entity.get("kind") == "cube" or
            (entity.get("kind") == "model" and entity.get("part_count") == 1 and entity.get("parts_omitted") == 0
             and isinstance(entity.get("parts"), list) and len(entity["parts"]) == 1))


def _task_material(task, constraints, attachments, planning_scene=None):
    content = [{"type": "input_text", "text": json.dumps(
        {"task": task, "constraints": constraints}, ensure_ascii=False)}]
    for attachment in attachments:
        name = attachment["name"]
        if "summary" in attachment:
            content.append({"type": "input_text", "text": json.dumps(
                {"attachment": name, "summary": attachment["summary"]}, ensure_ascii=False)})
        else:
            url = attachment.get("image_url")
            if not isinstance(url, str) or not url.startswith("data:image/"):
                raise ValueError("参考图必须是随题提供的图片数据")
            content.append({"type": "input_text", "text": json.dumps({"attachment": name}, ensure_ascii=False)})
            content.append({"type": "input_image", "image_url": url})
    if planning_scene is not None:
        content.append({"type": "input_text", "text": json.dumps({"project_snapshot": planning_scene}, ensure_ascii=False)})
    return content


def _request_payload(content, config, segment, prior, instructions):
    fields, instruction = (BRIEF_FIELDS, _COMPACT_INSTRUCTION) if segment == "compact" else _SEGMENTS[segment]
    if segment == "steps":
        content = [*content, {"type": "input_text", "text": json.dumps({"prior_plan_sections": prior}, ensure_ascii=False)}]
    schema = {
        "type": "object",
        "properties": {field: {"type": "array", "items": {"type": "string"}} for field in fields},
        "required": list(fields), "additionalProperties": False,
    }
    return {
        "model": config.model, "reasoning": {"effort": config.reasoning_effort},
        "input": [{"role": "user", "content": content}], "instructions": instructions + "\n" + instruction,
        "tools": [], "store": False, "stream": True,
        "text": {"format": {"type": "json_schema", "name": f"task_brief_{segment}", "strict": True, "schema": schema}},
    }


def _validate_fields(data, fields):
    if not isinstance(data, dict) or set(data) != set(fields):
        raise IncompleteModelResponse("拆题段字段与本次请求不符")
    for field in fields:
        items = data[field]
        if not isinstance(items, list) or not all(isinstance(item, str) and item.strip() for item in items):
            raise IncompleteModelResponse(f"拆题段 {field} 需要非空文本条目")
        if field in ("tasks", "steps") and not items:
            raise IncompleteModelResponse(f"拆题段 {field} 至少需要一项")
    return data


def _read_brief(response, fields=BRIEF_FIELDS):
    if not isinstance(response, dict) or response.get("status") != "completed":
        raise IncompleteModelResponse("拆题模型没有完成本次请求")
    parts = [p["text"] for message in response.get("output", []) if message.get("type") == "message"
             for p in message.get("content", []) if p.get("type") == "output_text" and isinstance(p.get("text"), str)]
    try:
        brief = json.loads("".join(parts))
    except ValueError:
        raise IncompleteModelResponse("拆题模型未返回可读取的 JSON 清单") from None
    return _validate_fields(brief, fields)


async def _request_brief(config, payload, timeout_s):
    fields = payload["text"]["format"]["schema"]["required"]
    return await request_json(config, payload, timeout_s, lambda response: _read_brief(response, fields))


def run_task_planner(task: str, constraints: str, config: AgentConfig, *, attachments=(),
                     timeout_s=300, cancelled=None, checkpoint=None, save_checkpoint=None,
                     on_diagnostic=None, planning_scene=None, solution_guidance="") -> dict[str, list[str]]:
    """Allow timeout_s per segment. Persist validated segments before starting the next request."""
    if not isinstance(task, str) or not task.strip() or not isinstance(constraints, str):
        raise ValueError("请提供原始题面，任务限制可留空")
    attachments = tuple(attachments)
    content = _task_material(task, constraints, attachments, planning_scene)
    instructions = _INSTRUCTIONS + "\n" + _EXECUTION_MODE[config.tool_profile]
    guide = _PLANNING_GUIDE.read_text(encoding="utf-8").strip()
    step_instructions = instructions + "\n依据当前快照选择下列适用方法，略去用不上的操作。\n" + guide
    if config.tool_profile == "full":
        step_instructions += ("\n若在闭合源实体上判断多个点的有符号距离阈值，可共用距离场并复核跨阈值的点。"
                              "点排序只覆盖实际复核的候选，近似重建的闭壳只能证明重建件自身的性质。")
    step_material = content
    if solution_guidance:
        step_material = [*content, {"type": "input_text", "text": json.dumps(
            {"optional_solution_guidance": solution_guidance}, ensure_ascii=False)}]
        step_instructions += "\n参考流程只帮助选择操作。用原题的交付目标决定何时停止测量。"
    signature = [step_material, config.base_url, config.model, config.reasoning_effort, step_instructions, _SEGMENTS]
    fingerprint = hashlib.sha256(json.dumps(signature, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    valid_checkpoint = (isinstance(checkpoint, dict) and checkpoint.get("version") == 1
                        and isinstance(checkpoint.get("completed"), dict))
    resume_segments = valid_checkpoint and checkpoint.get("fingerprint") == fingerprint
    cached = checkpoint["completed"] if resume_segments else {}
    if not resume_segments and not solution_guidance and _compact_read_task(task, constraints, planning_scene, attachments):
        compact_fingerprint = hashlib.sha256((fingerprint + _COMPACT_INSTRUCTION).encode()).hexdigest()
        if cancelled and cancelled():
            raise InterruptedError("拆题已取消")
        if valid_checkpoint and checkpoint.get("fingerprint") == compact_fingerprint:
            try:
                return validate_brief(checkpoint["completed"].get("compact"))
            except ValueError:
                pass
        payload = _request_payload(content, config, "compact", {}, step_instructions)
        try:
            brief = run_request(_request_brief, config, payload, timeout_s, cancelled, progress=on_diagnostic,
                                request_context={"stage": "planning", "segment": "compact"}, retry_transient=True)
            brief = _validate_fields(brief, BRIEF_FIELDS)
        except (IncompleteModelResponse, ModelRequestTimeout):
            # Restart in dependency order. A retry may then resume even if the first section fails.
            if save_checkpoint:
                save_checkpoint({"version": 1, "fingerprint": fingerprint, "completed": {}})
        else:
            brief = validate_brief({field: brief[field] for field in BRIEF_FIELDS})
            if save_checkpoint:
                save_checkpoint({"version": 1, "fingerprint": compact_fingerprint, "completed": {"compact": brief}})
            return brief
    completed = {}
    brief = {}
    for segment, (fields, _) in _SEGMENTS.items():
        if cancelled and cancelled():
            raise InterruptedError("拆题已取消")
        try:
            section = _validate_fields(cached.get(segment), fields)
        except ValueError:
            # Steps depend on both earlier sections, including after recovery from a damaged checkpoint.
            cached = {}
            payload = _request_payload(step_material if segment == "steps" else content, config, segment, brief,
                                       step_instructions if segment == "steps" else instructions)
            section = run_request(_request_brief, config, payload, timeout_s, cancelled,
                                  progress=on_diagnostic, request_context={"stage": "planning", "segment": segment},
                                  retry_transient=True)
            section = _validate_fields(section, fields)
            completed[segment] = section
            if save_checkpoint:
                save_checkpoint({"version": 1, "fingerprint": fingerprint, "completed": dict(completed)})
        else:
            completed[segment] = section
        brief.update(section)
    return validate_brief({field: brief[field] for field in BRIEF_FIELDS})
