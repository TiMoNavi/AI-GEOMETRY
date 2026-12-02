# 安格体素参考文献

## 开源实现精读

vengi 的 VoxEdit 是安格“同一对象上编辑、撤销、再查询”的直接参照。已固定上游提交 `39bc937f0fbc7719461b5b0ee633f42d20268d34`。精读从一个带状态断言的笔刷测试出发，追踪对象身份、局部更新、存档与回放，并记录了上游 Lua 连通拆分脚本的小实验。[VoxEdit 中文精读](vengi-VoxEdit-精读.md) · [本地源码](vengi/) · [编辑与撤销测试](vengi/src/tools/voxedit/modules/voxedit-mcp/tests/ToolsTest.cpp)

单独的应用研究用“两块板共享几何，只给 A 开方孔”推演安格的写入、测量和历史接口，并附可复跑的板件对照。研究还核查了跨块接缝、装配重挂，以及人和 AI 共用生成参数时的尺寸偏差。[VoxEdit 模块在安格中的应用研究](../docs/VoxEdit模块在安格中的应用研究.md) · [板件实验](../experiments/geometry/voxedit_plate_reference.py)

## 按三个通用性命题选读

本目录收录 47 份论文 PDF。下表选出六篇，分别为稀疏空间表示、可编辑几何和组合推理提供研究依据；后表另列三篇及中文精读。其余论文可按文件名浏览，例如 [PointNet](PointNet.pdf)、[NeRF](NeRF.pdf) 和 [fVDB](fVDB.pdf)。实验与对照设计见[安格立方体世界模型研究方案](../docs/安格立方体世界模型研究方案.md)。

| 命题 | 论文与本地全文 | 建议先读 | 安格可以借鉴的问题 |
| --- | --- | --- | --- |
| 表示 | Hornung 等，2013，[OctoMap](OctoMap.pdf)，17 页。[项目与出处](https://octomap.github.io/) | §3.2–3.4 概率融合、多分辨率查询、压缩 | 哪些空间已知为空，哪些尚未观测？粗格查询保留了什么信息？ |
| 表示 → 操作 | Frisken 等，2000，[Adaptively Sampled Distance Fields](ADF.pdf)，8 页。[研究机构原文](https://www.merl.com/publications/TR2000-15) | §3 自适应距离场，§4.1 雕刻 | 格角距离如何支持局部重建和编辑，细分准则与误差保证有什么差别？ |
| 操作 → 导出 | Ju 等，2002，[Dual Contouring of Hermite Data](DualContouring.pdf)，8 页。[作者全文](https://www.cs.rice.edu/~jwarren/papers/dualcontour.pdf) | §2.2–2.3 格边交点、法向和顶点求解，§3 自适应提取 | 同样的格子尺寸下，额外保存哪些边界信息能恢复尖角？ |
| 表示 → 操作 | Museth，2013，[VDB: High-Resolution Sparse Volumes with Dynamic Topology](VDB.pdf)，22 页。[作者全文](https://www.museth.org/Ken/Publications_files/Museth_TOG13.pdf) | §2 分层数据结构与局部访问 | 稀疏体积经反复修改后，局部访问成本、内存和更新时间如何随活跃区域改变？ |
| 推理 | Hsu、Mao、Wu，2023，[NS3D: Neuro-Symbolic Grounding of 3D Objects and Relations](NS3D.pdf)，10 页。[CVPR 论文页](https://openaccess.thecvf.com/content/CVPR2023/html/Hsu_NS3D_Neuro-Symbolic_Grounding_of_3D_Objects_and_Relations_CVPR_2023_paper.html) | §3.1、§3.3 指代程序与执行，§4.3 泛化 | 如何把“某物旁边的物体”转成有中间结果的几何查询，怎样测试未见关系组合？ |
| 推理评测 | Johnson 等，2017，[CLEVR: A Diagnostic Dataset for Compositional Language and Elementary Visual Reasoning](CLEVR.pdf)，10 页。[CVPR 论文页](https://openaccess.thecvf.com/content_cvpr_2017/html/Johnson_CLEVR_A_Diagnostic_CVPR_2017_paper.html) | §3 可执行问题程序，§4.7 组合泛化 | 如何用生成程序给出真值，再把见过的属性组合成新的测试条件？可迁移的是评测设计。 |

## 最初的三篇论文

如果你最关心“立方体怎么递归细分”，先读 VoxLution §3.1 和 §3.3。如果你最关心“AI 在解题中做了什么”，接着读 VoxPoser 图 2 和 §4。要处理随时间变化的占用状态，再看 OccWorld 图 2–4。三份中文笔记都列出了原文图表和实验条件。

| 论文 | 本地全文 | 中文精读 | 下载版本与出处 |
| --- | --- | --- | --- |
| VoxLution | [PDF，18 页](VoxLution.pdf) | [从八个子格到一个房间](VoxLution-精读.md) | 2026-10-30，[arXiv v1](https://arxiv.org/abs/2610.41501v1)，含补充材料 |
| VoxPoser | [PDF，23 页](VoxPoser.pdf) | [从语言指令到空间约束和动作](VoxPoser-精读.md) | CoRL 2023，[PMLR 第 229 卷](https://proceedings.mlr.press/v229/huang23b.html)，含附录 |
| OccWorld | [PDF，11 页](OccWorld.pdf) | [从历史占用到下一帧](OccWorld-精读.md) | 2023-11-27，[arXiv v1](https://arxiv.org/abs/2311.16038v1)。后发表于 [ECCV 2024](https://www.ecva.net/papers/eccv_2024/papers_ECCV/html/2024_ECCV_2024_paper.php)，笔记页码采用本地版本 |

## 同一个空间位置，三篇论文分别问什么

| 问题 | 输入 | AI 的工作 | 输出与评价 |
| --- | --- | --- | --- |
| VoxLution：这个位置在更细尺度上可能长什么样？ | 房间类型，可附家具布局；生成时还可见较粗的几何和相邻块 | 自回归预测八个子格的占用模式，训练过的解码器再提取网格 | 生成的室内场景。评测对比分块后的场景分布、表面点云特征和渲染图特征 |
| VoxPoser：为了完成这句话，这个位置适不适合到达？ | 自然语言任务和机器人观测到的三维场景 | 生成程序，结合感知结果构造吸引、避让等价值图 | 规划器给出运动路点，执行首个路点后闭环更新。评测看操作成功率及受扰动后的表现 |
| OccWorld：按照已有运动，这里下一时刻可能出现什么？ | 历史三维语义占用和自车状态 | 将场景压缩为离散编号，再联合预测下一帧的场景和自车运动 | 未来语义占用和自车轨迹。评测看不同预测时长的 IoU、mIoU、轨迹误差与碰撞率 |

## 把三篇论文放回第 05 题

题面给定一把椅子的三种摆放位置，要求检查其完整占地、是否穿墙、距每个门洞是否至少 1 m，再在通过的位置中选移动距离最小的一种。以下是安格的设计推演，尚未在原模型上实现或测试。[本地赛题](../competition/比赛题目.md) · [测量口径](../competition/比赛要求与说明.md)

1. **复用 VoxLution 的分层编码。** 给每个立方体约定八个子格的顺序，用八位表示哪些子格含有原始表面。在需要判定实心重叠时，还要区分内部、外部和边界。对于距离阈值，只在现有误差区间足以改变结果的地方继续细分。赛题提供原始三角面，边界可以回到原面上核验。
2. **复用 VoxPoser 的任务表达。** 让 AI 明确输出测量对象为“椅子完整占地边缘”和“室内墙面处的门洞底边”，比较符为“≥”，阈值为“1 m”。用这条规则逐一检查题面给定的三个位置。只有需要为失败位置另提平移方案时，才需要搜索新位置；价值图可帮助排列优先级。
3. **区分离散状态与预测。** 第 05 题的三个副本及其位置已经给定，可以直接计算各自的占用。OccWorld 提供的是针对未知未来的预测方法。若扩展安格去研究人在持续移动椅子时下一刻的位置，才会遇到这类学习问题。即便转到第 08 题，已知铰链的连续旋转也应按几何运动处理，逐帧占用不能证明两个采样角度之间没有接触。

最有辨识力的验证，是把椅子放到恰好距门洞 1 m 的位置，再向两边做已知微小平移。分别记录 AI 解析出的规则、几何查询的距离区间、最终判定和计算成本。这样可以区分失败究竟来自读错题意、输入几何、离散误差，还是阈值比较。三篇论文都没有在这套赛题上报告过该实验。
