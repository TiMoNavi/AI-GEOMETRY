---
name: angrid-geometry
description: 在 AnGrid 编辑器中观察、测量或编辑三维模型，以及比较赛题解法时使用。根据几何证据选择操作，在当前版本验证结果。
---

# 操作 AnGrid 编辑器

根据本轮绑定工程的 MCP 模式选择工作流。恢复会话后，以本轮可发现的操作为准。

- `voxel` 使用[体素工作流](references/voxel-workflows.md)，从带版本的部件选区获得几何证据。
- `full` 使用[几何观察、测量与编辑工作流](references/geometry-workflows.md)。做解法对照或复现实验时，还可查阅[解题试验指南](../../../docs/skill工具调用研究草案/SKILL.md)。

在 MCP 客户端可读取 `angrid://skills/angrid-geometry/workflows` 获取当前模式对应的工作流。通过 `search_tools` 搜索具体几何关系，`describe_tool` 核对参数，`call_tool` 执行。每次调用用 `source_message` 简述对象和要核验的事实。

先确定对象、坐标系、测量量和容差。用上下界判定阈值。报告排序时，核对相邻两项的区间能否分开。判定运动受阻需要穿入见证，声称全程通过需要覆盖整个行程。

连续写入使用最近成功回执中的 `state`。在一组相关编辑结束后的快照上复测目标。发生版本冲突时读回当前状态，连接中断后重试同一写入时复用原 `call_id` 和参数。
