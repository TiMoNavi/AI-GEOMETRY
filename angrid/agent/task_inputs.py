"""Read the user-supplied views and model geometry for a fresh planning request."""

import base64
import binascii
from pathlib import Path

from ..importers.task_attachments import IMAGE_TYPES, inspect_attachment
from ..persistence.project_data import MAX_ATTACHMENT_BYTES


def solution_guidance(request):
    value = request.get("solution_guidance", "")
    if not isinstance(value, str) or len(value) > 20000:
        raise ValueError("参考解法须为至多 20000 个字符")
    return value.strip()


def prepare_task_inputs(request):
    statement = request.get("task_statement")
    constraints = request.get("task_constraints", "")
    files = request.get("task_attachments", [])
    if not isinstance(statement, str) or not statement.strip() or len(statement) > 20000:
        raise ValueError("题面须为 1–20000 个字符")
    if not isinstance(constraints, str) or len(constraints) > 20000:
        raise ValueError("限制须为至多 20000 个字符")
    if not isinstance(files, list):
        raise ValueError("附件必须为列表")
    attachments = []
    names = set()
    total = 0
    for item in files:
        if not isinstance(item, dict) or set(item) != {"name", "data_url"}:
            raise ValueError("附件需要文件名和内容")
        name, url = item["name"], item["data_url"]
        if (not isinstance(name, str) or not name.isprintable() or not 0 < len(name) <= 255
                or any(c in name for c in "/\\:") or name.casefold() in names):
            raise ValueError("附件名称无效或重复")
        names.add(name.casefold())
        ext = Path(name).suffix.lower()
        if ext not in {".glb", *IMAGE_TYPES}:
            raise ValueError("请上传 GLB、PNG、JPEG 或 WebP")
        if not isinstance(url, str):
            raise ValueError("附件内容无效")
        header, sep, encoded = url.partition(",")
        if not sep or not header.startswith("data:") or not header.endswith(";base64"):
            raise ValueError("附件需要 base64 编码")
        try:
            data = base64.b64decode(encoded, validate=True)
        except binascii.Error as exc:
            raise ValueError("附件编码无效") from exc
        total += len(data)
        if total > MAX_ATTACHMENT_BYTES:
            raise ValueError("附件合计不能超过 32 MiB")
        meta = {"name": name, "file": f"{len(attachments)}{ext}", **inspect_attachment(name, data)}
        attachments.append((meta, data))
    return statement.strip(), constraints.strip(), attachments
