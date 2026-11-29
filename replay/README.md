# 十题工程与 AI 作答记录

## 在工作台回放 AI 操作

按仓库首页的说明安装 Python 和前端依赖后，在本目录打开终端。以下命令播放第 06 题，将题号换成 1 至 10 中的任意数字即可切题。

```sh
python play.py 06
```

浏览器会打开该题的工作台。在「历史」面板点击「回放最近一轮 AI 操作」，逐步查看 AI 选择的部件、查询过的区域和修改前后的场景。每次启动都会在临时目录恢复该题的原工程、摆位副本和调用记录。需要保留交互修改时，在退出前使用「下载当前工程文件」。按 Ctrl+C 结束回放。

## 查看和下载逐题文件

在 AnGrid 的「工程文件」中点击「打开本地工程文件」，打开任意一题的 `project.angrid`。每个文件包含该题用过的几何资产，导入后可以直接查看场景、切换分支，在「操作历史」中选择步骤并复查测量。打开已保存的场景不需要模型服务或 API 密钥。

表中的答卷保留了 AI 给出的测量值和结论。点击答卷中的工程或模型链接可以取得对应文件。工具记录按原运行的调用编号保存，在 JSON 中查找该编号即可核对参数、执行状态和回执。

第 05、06、10 题取自优化后的独立运行，其余七题取自同日归档的十题复测。逐题耗时、业务调用、节点查找和模型用量见 [metrics.json](metrics.json)。

| 题号 | 题目 | 工程 | AI 答卷 | 工具记录 |
| --- | --- | --- | --- | --- |
| 01 | [判断椅子与门、窗、画框的位置关系](task01/prompt.md) | [打开工程](task01/project.angrid) | [读答卷](task01/answer.md) | [查回执](task01/calls.json) |
| 02 | [检查球与正方体的位置关系，以及椅子的接触情况](task02/prompt.md) | [打开工程](task02/project.angrid) | [读答卷](task02/answer.md) | [查回执](task02/calls.json) |
| 03 | [测量模型的尺寸、面积和体积](task03/prompt.md) | [打开工程](task03/project.angrid) | [读答卷](task03/answer.md) | [查回执](task03/calls.json) |
| 04 | [检查房间中的家具摆放](task04/prompt.md) | [打开工程](task04/project.angrid) | [读答卷](task04/answer.md) | [查回执](task04/calls.json) |
| 05 | [比较椅子的三种摆放位置](task05/prompt.md) | [打开工程](task05/project.angrid) | [读答卷](task05/answer.md) | [查回执](task05/calls.json) |
| 06 | [加宽房间，并让窗户保持居中](task06/prompt.md) | [打开工程](task06/project.angrid) | [读答卷](task06/answer.md) | [查回执](task06/calls.json) |
| 07 | [拉高正方体，把球底切平](task07/prompt.md) | [打开工程](task07/project.angrid) | [读答卷](task07/answer.md) | [查回执](task07/calls.json) |
| 08 | [检查开门时是否碰到椅子](task08/prompt.md) | [打开工程](task08/project.angrid) | [读答卷](task08/answer.md) | [查回执](task08/calls.json) |
| 09 | [根据几何形状识别房间中的物体](task09/prompt.md) | [打开工程](task09/project.angrid) | [读答卷](task09/answer.md) | [查回执](task09/calls.json) |
| 10 | [将火箭与发射台对接](task10/prompt.md) | [打开工程](task10/project.angrid) | [读答卷](task10/answer.md) | [查回执](task10/calls.json) |

第 05 题的四种摆位和第 08 题的两种开门状态各自保留了工程副本。第 06、07、10 题保留 AI 实际提交的四个 GLB，见相应答卷。

各题输入来自 AI + GEOMETRY 2026 的球与正方体、房间和火箭场景。题面中以 `competition/` 开头的输入路径从仓库根目录解析。[官方任务页](https://hack26.ctrlpath.co/zh-CN/tasks)
