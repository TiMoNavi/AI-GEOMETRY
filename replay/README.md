# 十题工程与 AI 作答记录

## 在工作台播放原始调用

先按[仓库首页](../README.md)安装 Python 和网页依赖。回到仓库根目录运行下列命令，即可在临时工作区打开第 06 题的原始回放。将最后的 6 换成 1 到 10 可切换题目。

```sh
python replay/play.py 6
```

网页中点选历史记录可同时查看当时的场景、操作和回执。用完后在终端按 Ctrl+C 结束。

## 单独打开工程

在 AnGrid 首页选择「导入工程文件」，打开任意一题的 `project.angrid`。每个文件包含该题用过的几何资产，导入后可以直接查看场景、切换分支，在「操作历史」中选择步骤并复查测量。打开已保存的场景不需要模型服务或 API 密钥。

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
