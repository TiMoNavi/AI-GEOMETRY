"""Write a contest task as a UTF-8 JSON request for the workbench agent."""

import argparse
import json
from pathlib import Path


CATALOG = Path(__file__).resolve().parents[2] / "competition" / "contest-agent-tasks.json"
PROMPT = (
    "在赛题工程「{name}」中独立完成题目 {number}。本工程是新建的空白工程，只在本工程内导入、实例化和编辑模型。"
    "模型路径：{model_path}。\n\n完整赛题要求：\n{description}\n\n"
    "请实际使用当前工程绑定的 AnGrid 工具执行可行的观察、测量和编辑，按照回执复核结果。"
    "完成后用中文给出测量数值、单位、参照系、精度或误差、几何证据，以及确实未完成或工具不支持的步骤。"
    "不要把计划或文字说明写成已完成的几何编辑，不要修改其他工程。"
)


def main():
    catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
    tasks = {task["number"]: task for task in catalog["tasks"]}
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("number", choices=tasks, help="Contest task number, e.g. 10")
    parser.add_argument("output", type=Path, help="Output JSON file")
    args = parser.parse_args()

    fields = {"model_path": catalog["model_path"], **tasks[args.number]}
    request = {"message": PROMPT.format_map(fields)}
    args.output.write_text(json.dumps(request, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
