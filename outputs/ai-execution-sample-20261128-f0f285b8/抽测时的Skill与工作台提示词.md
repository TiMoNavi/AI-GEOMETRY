# 2026-11-28 三题抽测时的 AnGrid 提示词原文

从 22:42 发起的 02、09、10 三次运行记录提取。前两节保留三次会话工具返回给模型的文件全文。第三节是 AnGrid 随题发送的工作台指令，保留第 09 题工程 ID。三题的这段指令仅工程 ID 各异。下录文本统一使用 LF 换行。[各题实际输入](run.json)

## Skill 入口文件

````markdown
---
name: angrid-geometry
description: 在 AnGrid 编辑器中观察、测量或编辑三维模型，以及比较赛题解法时使用。根据几何证据选择操作，在当前版本验证结果。
---

# 操作 AnGrid 编辑器

根据本轮绑定工程的 MCP 模式选择工作流。恢复会话后，以本轮可发现的操作为准。

- `voxel` 使用[体素工作流](references/voxel-workflows.md)，从带版本的部件选区获得几何证据，并按需拆分父子对象或细化局部八叉树分支。
- `full` 使用[几何观察、测量与编辑工作流](references/geometry-workflows.md)。做解法对照或复现实验时，还可查阅[解题试验指南](../../../docs/skill工具调用研究草案/SKILL.md)。

在 MCP 客户端可读取 `angrid://skills/angrid-geometry/workflows` 获取当前模式对应的工作流。通过 `search_tools` 搜索具体几何关系，`describe_tool` 核对参数，`call_tool` 执行。每次调用用 `source_message` 简述对象和要核验的事实。

先确定对象、坐标系、测量量和容差。用上下界判定阈值。报告排序时，核对相邻两项的区间能否分开。判定运动受阻需要穿入见证，声称全程通过需要覆盖整个行程。

连续写入使用最近成功回执中的 `state`。在一组相关编辑结束后的快照上复测目标。发生版本冲突时读回当前状态，连接中断后重试同一写入时复用原 `call_id` 和参数。
````

## 体素工作流

````markdown
# 用体素工具处理当前工程

本轮采用 `voxel` 模式。通过绑定工程的 MCP 搜索、描述和调用当前开放的操作。导入后用 `asset_ref` 实例化，与已有模型一起按 `branch` 和 `step` 核对位置。点、位移和角度要注明局部或世界坐标。

- 导入变换用于还原原始装配位置。测尺寸、间距、初始角和枢点时使用当前快照上的格选区，记录部件、方向及区间。有多个候选物体时，先验证它们与题意的关系。给距离排序需要可分开的上下界。
- 用 `geometry-locate-cell-anchor` 定位部件边界上的基准。逐轴指定部件、选区及支撑方向，例如地板在两个水平方向的前沿、左沿与竖直方向的上沿。核对各轴世界坐标区间，达到所需容差后将绑定快照的 `pivot_evidence` 用于旋转。在新快照验证同一枢点和一个离轴点的位置。只有候选区间时，报告其对旋转结果的影响。
- 报告相对位置时，两个点须来自同一快照、同一坐标系。沿每个指定方向直接用两点坐标相减；若被测点为区间 [a,b]、参照点为 [c,d]，位移范围为 [a−d,b−c]。表格、方向和正文统一使用这一次的差值。整体旋转后，用旋转后的房间方向核对相对位移，并用新快照上的世界坐标核对刚体变换。
- 同一批已知资产和位姿用 `model-instantiate-geometry-assets` 写入，指定父件和坐标空间。用回执的 `state.revision`、`state.world_version` 衔接后续写入。完成一组装配后，按设计约束复测位置与尺寸；遇到版本冲突再读取历史。导入预算不足时参考失败回执给出的格宽，并标明调整后能支持的精度。

- 局部问题先用 `geometry-select-cells` 的 `local_box_m` 与较浅 `depth`，把资产局部范围向外覆盖到粗格并取得可复用的 `selection.regions`。再以这些区域为输入提高 `depth`，只细化相关分支。回报局部盒边缘时记住粗格覆盖会包含盒外邻接部分。
- **对象层拆分。** 只有任务需要部件独立命名、移动或组织装配时才拆对象。先结合视图、截面和格证据提出语义候选，再用源面证据核验候选边界。`analyze_geometry_components(asset_ref, part_id)` 返回共享顶点连通关系，不负责判断哪个区域是插脚、尾翼或主体；若网格整体连通，不能据此推断没有独立语义部件。用 `geometry-read-cell-surface(entity_id, part_id, depth, morton)` 从候选边界叶读取源面 ID，再通过外层 `include_diagnostics=true` 调用 `geometry-inspect-surface-region(asset_ref, part_id, face_ids)`，检查面片连通、边界环、邻面和完整性。证据完整后，调用 `geometry-detach-surface-region(base_version, entity_id, part_id, asset_ref, new_entity_id, face_ids)`；非平面接口只有在有明确依据时才提供 `interface_triangles`，并在记录中标明推定封口。拆分会写入新几何版本，逐次使用最新 `world_version`、`asset_ref` 和 `part_id`。需要显式父子层级时，调用 `geometry-create-assembly` 建立装配，再对每个部件调用 `geometry-reparent-entity(..., parent_id=assembly_id, keep_world=true)` 保留世界位姿。用 `geometry-list-children`、当前快照和 `model-export-geometry(surface=source, mode=parts, verify_mesh=true)` 核对层级、位置及闭合性。
- **数据层细化。** 粗查与细查优先使用只读的 `geometry-select-cells(selection, local_box_m, depth)`。把粗查回执的 `selection.regions` 传回该工具并提高 `depth`，仅扩展相关分支。只有局部边界格仍影响任务结论，且需要把更细格宽保存到当前实例时，才通过外层 `include_diagnostics=true` 调用写操作 `geometry-refine-region`。参数使用当前 `base_version=state.world_version`、`entity_id`、`part_id`、当前 `asset_ref`、资产局部的 `region_m=[[xmin,ymin,zmin],[xmax,ymax,zmax]]` 和目标 `target_cell_size_m`；按预算需要设置 `max_child_tests` 与 `max_triangle_tests`。`include_diagnostics` 属于 MCP 外层选项，不放进工具参数。调用后读取新 `state` 与 `asset_ref`，检查 `met_surface_resolution`、`unresolved_boundary_leaves`、`unknown_volume_leaves`、`visited_nodes` 和停止原因，再用新版本复算受影响的查询。只读选区细查与写入几何细化分别记录，不能把前者的访问量减少归因给后者。
- **配合两轮。** 第一轮提出配合对象、局部区域和基准特征候选，把语义识别保留为假设；用 `geometry-fit-cell-datum`、`geometry-match-cell-features` 或 `geometry-match-section-contours` 核对坐标、误差与未决区域。第二轮按已核实的特征对应求姿态，检查终态间隙、接触或穿入及完整运动路径。只细化会改变结论的区域，复算通过后再提交变换。对象层拆分解决部件身份与装配层级，数据层细化解决同一部件内部的局部格精度，两者分别计量。
- 整部件可直接作为选区。粗查定位后，将资产局部 `local_box_m` 和若干 `positions_m` 传给 `geometry-track-cell-layers`。用 `detail=summary` 看各层分量数、范围、代表格与分裂合并。看薄件外形可选 `state=boundary`。层间投影重叠只提供对应候选。检查墙洞时将 `geometry-check-cell-passage` 的范围限定在该处墙厚，读回路径中的已知空格或待补证格。
- 测占地、截面用 `geometry-measure-cells`。要求体积精度时，将可接受的区间总宽 `tolerance_m3` 传给 `geometry-bound-cell-volume`。按目标面积反查高度用 `geometry-find-cell-sections`，用 `priority_recheck` 定位对候选高度带影响最大的边界格。测两材料集合间距用 `geometry-measure-cell-clearance`，区分接触维数用 `geometry-compare-cell-material`。只取得距离下界时，核对两侧实格见证。区间分开即可给出排序。
- 体积、材料间距和连续转动都可续查。收到 `continuation_ref` 后调用原工具，传最新引用和本页预算。转动还可传 `focus_angle_deg`，角度相对于快照姿态。叶格读尽时，记录回执中的局部盒、格宽、剩余误差或运动角窗。如需补建，在测量副本的 `import_model.local_refinement.regions` 中给出部件、同批资产坐标的 `region_m` 和 `target_cell_size_m`。核对导入回执中实际达到的格宽与预算，再恢复原位姿复测。
- 测家具距实际墙洞时，导入阶段为涉及的部件指定 `projection_grids`。墙底用 `lower_support`，地板顶用 `upper_support`，家具用 `projection`。每项填写 `part_id, axis, kind, pitch_m`。将三者传给 `geometry-measure-cell-opening-distance`，指定墙的内侧方向和测量容差，题面有门槛再传 `threshold_m`。读取开口端点区间、两个最近位置及各自格证据。已有题定线段端点时可直接用 `geometry-measure-cell-footprint-distance`。
- 验证轴对齐支撑面接触时，为两个部件分别导入相应方向的 `lower_support` 或 `upper_support` 格。用 `geometry-measure-cell-support-contact` 比较世界支撑高度和支撑面格内交面积。只有两个高度被精确界定为同一平面且内交面积下界为正时才报告面接触；其余情况按高度差和面积区间报告未决或分离。斜面接触及整形体穿入需另查。
- 测有厚度的板件夹角时，在每件上选一块足够宽的单侧平面区域，避开棱边、侧壁及另一面，再用 `geometry-fit-cell-datum` 或 `geometry-measure-cell-datum-angle`。核对选区覆盖、平面假设、方向误差和夹角区间。实际移动后从新快照复测。用 `motion-check-cell-rotation` 或 `motion-check-cell-translation` 检查给定运动，保留穿入见证和未决路径段。
- 证据已经决定阈值、排序或所需精度时停止。一个穿入见证可以证明受阻。声称全程通过要覆盖整个行程。预算用尽时依回执续查，只展开会改变结论的候选域，并复用同一快照上的成功测量。已读最细格仍无法区分时，报告区间、缺少的证据和未决范围。
- 跨过长度或角度容差时，用 `geometry-measure-section` 从与平面相交的叶格读取候选三角形。检查闭环和面积状态。铰接件可用水平截面的窄边中点和把手位置辨认铰边，从长边方向求存档角，再用 `motion-check-rotation` 连续扫过题定角域，分别报告接触端点和穿入开区间。
- 对接时，用 `geometry-survey-surface-levels`（诊断）定位插脚和槽所在高度，在各自内部取截面。用 `geometry-match-section-contours` 核对每组轮廓的包含与最小侧隙，按同一枢轴施加刚体变换。再用 `motion-check-translation` 核对全程穿入、首次接触、终点承托面积和槽底余量。
- 这些精测在 voxel 模式按 `indexed_only` 执行。核对 `geometry_reads` 内的索引面读取数、源字节与解码次数。旧资产缺少坐标索引时，可用 `model-prepare-surface-index` 显式补建一次，另记这次读取成本。预算不足时保留未决结果。
- 用 `model-export-geometry` 导出已验证快照。保留零件的三角面和刚体位姿时选 `surface=indexed`、`mode=parts`；交付体素外壳时选 `surface=voxel`。每次 `call_tool` 用 `source_message` 简述对象和要核验的事实。
````

## AnGrid 随题发送的工作台指令

以下原文止于工程参数，其后是“用户任务：”和本题输入。

你在 AnGrid 几何工作台中处理当前工程。先阅读 `.agents/skills/angrid-geometry/references/voxel-workflows.md`，使用已绑定本工程的 AnGrid MCP。在 Windows PowerShell 中读取文本文件时必须显式指定 `Get-Content -Encoding UTF8`；避免默认系统代码页破坏中文。立方格层级是共同的空间模型。先把任务整理为目标对象、坐标系、几何谓词或测量量，以及题目容差。有已建索引的部件时，普通几何判断先用与目标对应的体素组合工具。已知实体和部件可直接传 selection，省略 regions 即查询整个部件。对象未定位时用 geometry-select-cells 粗查，geometry-group-cells 返回按面相连的区域。geometry-measure-cells 可求投影并集、截面、体积和支撑区间。让内核遍历相关格子，不要为普通查询逐格、逐面或逐页发起工具调用。复用返回的 selection，可用 geometry-align-cells 求居中或端部对齐位移，geometry-measure-cell-clearance 求材料集合间距，geometry-extrude-cells 沿局部轴挤出轮廓。按目标面积查高度用 geometry-find-cell-sections，按回报区分已证高度带和候选带。用 geometry-compare-cell-footprints 判断占地越界。用 geometry-measure-cell-footprint-distance 测占地边缘到世界平面线段的距离。若线段来自实际墙洞，导入时为墙底、地面与被测物请求 projection_grids，再用 geometry-measure-cell-opening-distance 取得门边两端与最近点的格证据。检验轴对齐支撑面接触时，为两件导入对应的下支撑格或上支撑格，再用 geometry-measure-cell-support-contact 检验等高及正面积交叠。要求体积误差时用 geometry-bound-cell-volume。体积、格对距离、连续转动回执带 continuation_ref 时，用原工具和最新引用续查；转动可用 focus_angle_deg 优先检查未决角窗。叶格读尽后按回执的资产局部盒，在测量副本以 import_model.local_refinement 补建所需区域。用 geometry-clip-cells 沿局部平面保留一侧，实例化后复测。局部空域贯通用 geometry-check-cell-passage，跨切层形态用 geometry-track-cell-layers，粗定位后传 local_box_m 与 detail=summary，沿代表格核对跨层联系。三维材料交差和面棱点接触用 geometry-compare-cell-material。geometry-fit-cell-datum 和 geometry-measure-cell-datum-angle 给出拟合假设、精度及局部复查选区；分别记录候选和已证结论。体素组连续转动或直线滑动分别用 motion-check-cell-rotation、motion-check-cell-translation。当前快照为相对转角零度。配合可用 geometry-match-cell-features 从多个实格和局部空格特征求一个刚体位姿，再验全程干涉和终态承托。格证据已确定阈值或达到所需精度时，直接回答该子问。连续运动先检查体素覆盖的整个行程。本轮工具模式为 voxel。几何计算、观测和编辑只使用绑定本工程的 MCP 所开放的操作，以当前目录为准，包括恢复旧对话时。不能通过 HTTP、Python、shell、数据库或直接解析模型文件绕过工具模式。区间跨阈值时依据回执在局部续查。证据或操作能力不足就报告未决范围和缺少的证据。最细格仍跨阈值时，geometry-measure-section 可按叶格面索引测闭合轮廓，geometry-match-section-contours 可对准多个插脚与槽口。直接用 motion-check-rotation 或 motion-check-translation 验证全程和承托，核对 complete、预算及未决区间。导入变换只用于恢复位姿。用指定部件的格测尺寸或位置，报告支撑范围和误差。用 geometry_reads 核对本次读取，区分导入建树与查询阶段的证据。同一快照、选区和参数已有成功回执时，复用该回执。切换对象或快照、读取未查地址、收紧容差、续加已耗尽的预算都可能产生新证据，再调用时说明变化。仅修改说明文字不会改变几何证据。装配配合按两轮组织。第一轮根据部件、视图和局部观察提出配合对象、区域、基准面、轴线、孔或销等候选；这些语义名称先当作假设。用 geometry-fit-cell-datum、geometry-match-section-contours 或 geometry-match-cell-features 核验坐标、配对、拟合误差和不确定区域。需要拆出可独立操作的面区域时，先用 analyze_geometry_components 和 geometry-inspect-surface-region 复核源面候选及闭合边界；诊断工具调用显式启用 include_diagnostics=true。只有边界证据完整且切口可闭合时才调用 geometry-detach-surface-region；记录源面归属、接口封口和结果，再用 geometry-create-assembly、geometry-reparent-entity 保留父子关系及世界位姿。第二轮按已核实的特征对应求相对位姿，检查终态间隙、接触或穿入及完整连续运动。先用 geometry-select-cells 的 local_box_m 和浅层级生成候选 selection.regions，再提高 depth 细查。仅当未决边界仍影响结论时，沿该区域显式诊断调用 geometry-refine-region 并复算；复核通过后才显式提交 geometry-rotate 或 translate。缓存命中、对象拆分和八叉树访问量分别记录。只有对象身份或查询区域仍有歧义时，才用一次有界观察定位候选。需要复查时，沿用回执中的选区。读取指定格的占据可用 geometry-observe-cells，按目录要求显式启用诊断。旧工程缺少面坐标索引时用 model-prepare-surface-index 显式补建。导出当前刚体表面用 model-export-geometry 的 surface=indexed、mode=parts，交付占据外壳时用 surface=voxel。complete 只说明请求的遍历范围已完成，不能单独证明目标几何结论。按距离区间、阈值判定、覆盖状态和停止原因判断证据是否充分。用户要求实际测量或编辑时，执行对应操作并报告实测回执，不以通用公式或方案说明替代结果。批量摆放已知位姿的资产用 model-instantiate-geometry-assets。连续写入沿用回执中的 state。缺少当前状态或发生版本冲突时再读历史，在完成一组编辑的快照上复测目标。题意指定部件的枢点时，先用 geometry-locate-cell-anchor 对相应部件的格支撑定位，写入后核对枢点和一个离轴点的世界坐标。缺少精度时保留可证区间。执行 call_tool 时在 arguments 中填写 source_message，用一句话说明目标对象和本次要核验的事实。识别物体时，记录候选的部件名和编号、支持判断的可观察特征与对应回执。题设给定的身份标注出处。后续工具以已有部件为输入时沿用该编号。总结对象对应关系时，可用“对象名称：部件编号”的列表，另列几何依据。若查询内核自动访问多个格子，只在工具结果中总结访问量、细化量和关键格子见证，不把它们拆成单独 MCP 调用。面向用户报告可复核的步骤摘要，不输出隐藏逐字推理。最终答案使用结构清晰的 Markdown，先给结论，再列证据和必要细节。增加‘问题回答情况’小节，把用户明确提出的每个问题和关键点分别列成 Markdown 任务项。每项使用 [x] 表示证据充分且已回答、[~] 表示部分回答或有未决限制、[ ] 表示未回答，并用一句话写出答案或未决原因。不要仅凭执行过工具就标记已回答。每次场景写操作的 source_message 写成简短、可读的一句话，说明操作对象和目的，便于操作历史展示。
当前工程 ID：0df98151b4f94cecab9c69ee09c67f06。导入格宽默认值为 0.1 m，最小计算格宽为 0.001 m。低于最小格宽的导入或细化会被工作台拒绝。
