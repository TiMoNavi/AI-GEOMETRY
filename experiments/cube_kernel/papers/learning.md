# 九篇论文里的候选、生成、约束与评测

页码从各本地 PDF 的第一页起算。作者仓库链接固定到本次查阅的提交和具体实现行；本页核对了原文与代码，没有重训这些模型。这里有三个不同的输出对象：建议下一步观察哪里、生成输入未给出的几何，以及核验已给定几何上的命题。它们能共用空间地址，但各自需要不同的正确性标准。

## 如何从任务得到可执行的空间问题

**VoxPoser。** PDF 第 4 页图 2 与 §3.2、第 5 页 §3.3 给出从语言到轨迹的链路。语言模型生成程序，借助视觉观测在工作空间内构造目标、避障等价值图，还可为姿态、夹爪等动作量分别建图。作者实现的 `PathPlanner.optimize` 对目标掩码取欧氏距离变换，组合目标与障碍代价，再从当前点搜索局部候选路点。AnGrid 可借用任务约束可以组合的接口。第 05 题实验的 `Candidate`、`run_path` 和 `assess` 已把多个候选的支撑、门距、占地等实测值组合成判断，代码中没有运行 VoxPoser 轨迹规划器。鉴别试例可取门距恰好等于阈值的摆位，再检查高价值候选是否仍附带满足硬约束的实测见证。[论文](../../../reference/VoxPoser.pdf) · [作者规划器](https://github.com/huangwl18/VoxPoser/blob/e3a4c9e57b6ecb45f91e19c80510091c8cbbcbce/src/planners.py#L19) · [本地候选约束实验](../../recursive_space_ab/placement/compare.py)

**PerAct。** PDF 第 4 页 §3.2–3.3 和图 2 展示从关键帧示范到体素动作的监督方式。把相机点与颜色写入工作空间格，把语言与体素块输入 Perceiver，预测平移格索引、离散转角、夹爪等；动作执行阶段调用运动规划器。作者 `QFunction.choose_highest_action` 在平移输出上取三维最大值并解码其余动作分类。对于 AnGrid，最接近的是从有限候选中优先选一个区域精查。当前已有区域排序工具，没有采用这套关键帧训练和动作分类器。可在固定精查预算下比较学习排序与按下界排序的首次见证成本，几何内核仍负责证明越界或间隙。[论文](../../../reference/PerAct.pdf) · [作者动作解码](https://github.com/peract/peract/blob/02fb87681c5a47be9dbf20141bedb836ee2d3ef9/agents/peract_bc/qattention_peract_bc_agent.py#L55) · [AnGrid 选择区域](../../../angrid/application/handlers/cell_priority.py)

**NS3D。** PDF 第 3 页图 2、§3.1 将指代表达解析成程序，第 4 页 §3.2–3.3 用对象点云构造单体、二元、三元关系特征，再执行程序为候选对象评分。作者 `ReferIt3DQSExecutor` 分别实现 `scene`、`filter`、`relate`、`relate_multi` 等算子。AnGrid 可让“左墙处门洞”先产生对象与参照的绑定，再把距离比较交给确定性几何查询。当前第 05 题原型输入已有对象身份，没有实现 NS3D 的学习式指代解析。诊断可保持几何不变，重排对象编号并改变措辞，分别检查选中的是哪条门洞底边，以及底边选对后距离是否正确。[论文](../../../reference/NS3D.pdf) · [作者程序执行器](https://github.com/joyhsu0504/NS3D/blob/d381f0e737b800924589d31c1c90bc3e51304691/models/modules/referit3d_reasoning.py#L76) · [AnGrid 摆位计算](../../recursive_space_ab/placement/compare.py)

**CLEVR。** PDF 第 3 页图 2 与 §3 让问题附带可执行的函数程序，第 8 页 §4.7 用训练与测试中不同的属性组合诊断泛化。作者 `answer_question` 在带场景图的事实对象上按依赖次序执行节点，例如 `filter`、`relate`、`count`。AnGrid 已有从不同 GLB 部件拆分生成相同世界三角面集合的变体。可进一步将阈值、等号、姿态和部件归属作为场景生成参数，以独立算法求真值，再单独评分“命题解释、几何判定、回执引用”。现有第 05 题实验只覆盖其中一部分，论文的 2D 图像问答准确率不能预测对这组几何边界的通过率。[论文](../../../reference/CLEVR.pdf) · [作者问题执行器](https://github.com/facebookresearch/clevr-dataset-gen/blob/f0ce2c81750bfae09b5bf94d009f42e055f2cb3a/question_generation/question_engine.py#L183) · [本地模型判分](../../recursive_space_ab/model/score.py)

## 稀疏候选与源数据的区别

**VoxFormer。** PDF 第 4 页图 2 与 §3.4 由图像深度形成初始体素查询，第 5 页 §3.5 式 (5) 在其余位置放置掩码向量，以可变形自注意力补全场景，最后输出语义类别。作者 `VoxFormerHead.forward` 用 proposal 将格分成两组，对候选位置取图像交叉注意力特征，填入其余位置的掩码向量后传播特征。AnGrid 的已有四态树会保留缺省未知；若将来接相机，可把预测概率存为独立的观测优先级属性。测试时遮去一片开口曲面，让预测开关改变下一次选区，同时确认缺少几何证据的区域仍然未决。[论文](../../../reference/VoxFormer.pdf) · [作者候选与掩码实现](https://github.com/NVlabs/VoxFormer/blob/63da92415447c2e97654bad977254c907f5ce703/projects/mmdet3d_plugin/voxformer/dense_heads/voxformer_head.py#L90) · [本地四态树](../layout.py)

**OccWorld。** PDF 第 4 页 §3.2、图 3 把三维语义占用嵌入后沿高度合并为鸟瞰特征，量化为码本编号；§3.3 与第 5 页图 4 对历史场景及自车特征做空间、时间建模，预测下一组 token 和自车运动。作者 `TransVQVAE.forward_autoreg_with_pose` 是带位姿的自回归入口。若移动体未来动作未知，这种模型可给预警或候选检查排序。当前已知门铰链及角度区间时，AnGrid 用连续区间几何查扫掠。可构造只在两个采样角度之间碰撞的案例，分别报告预测采样命中率与连续扫掠是否取得见证。[论文](../../../reference/OccWorld.pdf) · [作者自回归实现](https://github.com/wzzheng/OccWorld/blob/1ee7f77ecc4c984a4f7f6411d95c2e6e73806b6e/model/TransVQVAE.py#L214) · [连续运动几何](../../../angrid/geometry/motion/rotation_sweep.py)

## 三种粗到细生成方法

**XCube。** PDF 第 3 页 §3.1、图 3 在稀疏结构 VAE 解码时逐级上采样并预测保留哪些子格，§3.2 与第 4 页 §3.3 用不同尺度的潜在扩散模型生成层级结构及属性。作者解码循环依次运行上采样器、结构预测卷积、`struct_to_mask`，下一层接收预测掩码。AnGrid 可以借“先看父区域、再处理选中的子格”的数据流。当一次错误排除可能漏掉薄片时，父子掩码必须由已知覆盖关系或严格的排除条件决定。当前内核只采用显式子掩码和可计算界；可将学习分数用于改变遍历先后，并以穷举检查是否遗漏可能改变判定的叶格。[论文](../../../reference/XCube.pdf) · [作者稀疏解码循环](https://github.com/nv-tlabs/XCube/blob/8c4b837c37453bc1f93d89abbc3e1f8088a72c72/xcube/modules/autoencoding/sunet.py#L473) · [本地剪枝与前沿](../query.py)

**TRELLIS。** PDF 第 3–4 页 §3.1–3.2、图 2 将活跃格位置与各位置的结构化潜特征组合为 SLAT，再按输出格式训练不同解码器。第 5 页 §3.3 先采样稀疏结构，再在确定的位置采样局部特征。作者图像条件流水线分别公开 `sample_sparse_structure`、`sample_slat` 和 `decode_slat`。AnGrid 的相近设计是同一个空间地址按需访问多种负载，现有实现存的是有精确来源的面号与保守范围。未来生成资产可以把纹理或学习特征独立挂载，再生成新资产版本；对当前原件，测试开关视觉属性后源面引用与门距是否完全相同。[论文](../../../reference/TRELLIS.pdf) · [作者两阶段采样与解码](https://github.com/microsoft/TRELLIS/blob/193e0502b5cb3eb5997ec457d5340e95d09b158e/trellis/pipelines/trellis_image_to_3d.py#L162) · [本地边界负载](../surface_extent.py)

**VoxLution。** PDF 第 3 页 §3.1 式 (1) 把八个子格的表面占用打包为 0–255 的 ROC 编号，即各个二值位乘以对应二次幂再求和。§3.2–3.3 与第 4 页图 2 说明如何把局部模式排成稀疏序列，由自回归模型从粗到细生成；§3.5 在输出阶段提取网格。八位编码可直接验证，后续模型预测则需要独立训练与评测。作者项目页在此次核对时把代码按钮标为“Code (coming soon)”，链接指向页面自身锚点。AnGrid 的八位 `child_mask` 表示显式子槽，缺席子格按资产声明解释为空或未知，还需独立材料状态和源面引用。测试应同时覆盖缺省未知的开壳树及闭合实心树，特别是相同八位模式在不同缺省状态下能否正确解释。[论文](../../../reference/VoxLution.pdf) · [作者项目页及代码发布状态](https://daoyig.github.io/VoxLution/) · [本地掩码与缺省状态测试](../test_layout.py)
