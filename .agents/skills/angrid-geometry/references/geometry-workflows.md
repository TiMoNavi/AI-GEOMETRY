# 用立方格回答几何问题

看清目标部件时可调 `capture_view(entity_id, part_id, layout="sheet")`，在同一比例尺下对照各向投影。局部内部结构可用 `geometry-select-cells(format="ascii", selection, slice_axis, slice_m, depth)` 查看。要将导入 GLB 的连通壳体分为独立实体时，先用 `geometry-preview-split-components(asset_ref, part_id)` 核对面数、局部范围和内腔，再用同一资产引用执行 `geometry-split-components`。拆件回执给出可独立移动、取景及复测的子实体 ID。

按当前工程 MCP 的 `tool_profile` 选用本页流程。`voxel` 使用目录中开放的体素查询、变换和工程操作，可观察已存的格，导出采用 `model-export-geometry` 的 `surface=voxel`。如果最细叶仍无法区分两个解释，记录未决范围。下文的源面读取、基于源面的重新判格、原网格诊断及保真交付仅供 `full` 模式使用。恢复会话后以本轮目录为准。

先确定要找一个例子、列全候选、判断阈值，还是报告带精度的数值。以已有树上的材料、空域和边界格提出可检验的判断。复用上一条回执中的范围和世界位姿，先用候选选区查局部关系。题目要求整件统计或完整运动覆盖时，再将相应部件传给对应查询。需要跨步骤复用的结果按[主工作流](../SKILL.md)保存到工程。

需要逐面保真的切割交付时，在完整模式用 `geometry-split-part` 定位穿过切平面的八叉树叶格并裁切候选源三角面，用 `model-export-geometry(surface=source)` 导出。独立重开 GLB，核对保留面、裁切面和新增封口的谱系，再核对封口面积与闭合性。交付体素外壳时选择 `surface=voxel` 并记录格宽及占据状态。

## 从意图到可验证的几何关系

需要补齐场景上下文时，用 `state_read` 取得实体和 `geometry_ref`，历史状态由 `branch` 和 `step` 指定。候选部件尚未定位时可读包围盒和视图。只凭几何识别时，使用匿名输入，按占据分量和相邻切层提出候选。窄面边界或开口是否属于同一物体，可通过限定墙厚的空域通路、相邻截面和材料连接检验。

格地址、叶内表面和源面集合工具用于补充具体的未决证据。`analyze_geometry_components` 按共享顶点返回连通表面组件和面号，帮助拆解源几何；它报告的是连通关系，角色名称仍需结合位置、形状、邻接和视图判断。`geometry-inspect-surface-region` 检查调用方给出的源面集合及其边界。需要调用这些诊断操作时，先用 `include_diagnostics=true` 显式发现和描述，再把观察限制在未决区域。组合查询、截面、投影和运动操作根据显式目标、测量条件与运动参数返回所需证据。模型应记录候选解释、区分它们的观测和仍未确定的部分。

需要从连续网格中分出已确认区域时，先检查面集合的边界和邻面，再用外层 `include_diagnostics=true` 调用 `geometry-detach-surface-region`。其非平面切口需要调用方根据观测到的边界提供接口三角形。写入回执中的实体 ID、部件 ID 和新资产版本可供后续运动检查使用。若候选边界或接口补片仍是推断，先保留只读标注并把该推断写入结论。

## 为问题选观察范围

- 固定实体、部件、分支和历史步。目标不清楚时用 `state_read` 找实体和 `geometry_ref`，用 `list_geometry_parts(asset_ref)` 列部件，用 `query_entity_bounds` 了解源包围盒及占据盒。格地址用 `part_id, depth, morton` 标识，配合资产版本才能复查。切片、细化盒与切割平面均用资产局部坐标，长度单位为米。
- 将名词改写为可观察的关系。例如，“这块台面有向上开的凹槽吗”可以先找与上方外部连通的空区，再寻找周围的壁和下方的底。封闭的切片空区适合提出候选。通孔也能有这样的截面，浅槽可能在所选切片之上，开到侧边的槽可能没有闭合截面。按问题选择另一高度、方向或邻格来区分这些情况。
- 搜索范围应覆盖目标可能出现的位置。若目标是整个台面的细槽，粗层又没有可排除的线索，则把可疑表层全部纳入待查范围。在此范围内可优先展开最有信息的格，同时保留其余格。只有可验证的几何条件才足以排除一个区域。
- 源网格可用且能分出目标整件时，优先按连通分量和形状取证。同一部件的匿名候选多于精查名额时，可用 `geometry-prioritize-cell-regions`，传部件 `selection`、描述目标形状的 `goal` 和剩余名额 `region_budget`，默认本地排序。有几何线索的候选仍多于名额、要试验 Jev 的选区效果且时限允许时，以 `strategy="jev"` 对照同一批候选。按 `strategy_used` 记录实际路径，用回执的快照和非空 `selection` 调用 `geometry-select-cells`，提高深度取证。保留 `deferred_selection` 与未读区域，只有未知格的待查位置记为未决。

## 从用途找到几何证据

**门能否打开。** 在门洞附近寻找可动薄板和随板运动的突出件，区分固定门框、室内一侧和可能阻挡的物体。若题面给出铰轴定义，按门扇厚度、窄面和把手的相对位置求轴。以洞口确定关闭基准，在平面上试一个小角度来选向室内的转动方向。读入时门可能已经半开。用 `motion-check-cell-rotation` 时，把目标开角减去文件姿态相对关闭位置的开角。需要源几何复核时，将该开角传给 `motion-check-rotation` 的 `reference_angle_deg`。检查整个目标角域，含所有随动部件；把仅接触、正体积重叠、未能判定的区间分别读出，保留端点含义。回答“能开多大”要从关闭位置沿开门方向找首次阻碍。改变椅位时在各自快照中复查。同一扇门的静态距门测量才使用占地边缘到门洞底边的投影距离。

体素续查角窗停滞时，按当前快照核验仍未决的部件对。在索引面扫掠 `motion-check-rotation` 中指定 `surface_policy="indexed_only"` 和 `followup_strategy="local"`，可取得下一次观察建议。要对照 Jev 如何在层位调查与横截面之间选择，且允许网关耗时时，传 `followup_strategy="jev"`。读 `result.followup.strategy_used` 确认实际路径，若 `status="proposed"`，在同一快照执行 `next_call`。由层位和闭合轮廓定位活动接触特征，再验证临界角夹逼、截面对整件的覆盖和其余行程。

**只凭几何识别物体。** 在匿名输入上用占据格和连通区域提出候选。从格内面片、局部截面或邻格的材料连续性寻找反证。例如墙上矩形边框既像窗也像画框，沿墙厚检查这一片墙有没有贯通开口，并区分开口内的窗片与后方连续的墙材。用位置、厚度和围合关系确认宿主墙。相接的墙和地板可以共享一个几何分量，多件离散附件也可能同属一扇门。用当前模型的格地址或面集记录各区域，区分几何贴靠、组件归属和空间包含。遇到不足以区分的形状，保留“未知”及需要的下一次观察。

**寻找接口并规划配合。** 从两件几何的相对位置提出凸起、凹槽、支承面和入口候选。先用截面、表面高度和凹槽查询取得轮廓、深度和边界，再用同一坐标系描述尺寸、中心和法向。具体位置仍有歧义时，使用立方格或源面诊断确认开口、侧壁、底部和贯通出口。`geometry-match-planar-landmarks` 可比较满足平面刚体运动约束的多组对应；用轮廓、深度、侧隙和支承面筛选候选，对称时列明仍成立的解。按题面确定固定件、允许的自由度和先后次序。对需要先对正再直线插入的装配，以 `motion-check-translation` 检查整段运动和终态支承。若查询返回未决区间或证据缺失，在该位置继续取证。

## 面向赛题意图的调用链

### 08 门扇与开启阻挡

1. 用当前快照的门洞、薄板、突出件和障碍物体素选区建立候选清单。几何角色仍有歧义时，优先在候选范围比较层间连续性。若需要确认源网格如何连接，可用外层 `include_diagnostics=true` 调用 `analyze_geometry_components` 并检查其覆盖状态。
2. 从门扇的长边、窄边、门洞边界和连接关系推断铰轴、关闭姿态及开门方向，并记录这些推断的几何依据。工具不会替调用方识别门扇或计算语义上的铰链。
3. 用 `motion-check-cell-rotation` 输入移动部件和障碍部件的体素选区、世界枢轴、旋转轴及相对当前姿态的目标角域。先查全程，区分整段分离、穿入见证和未决区间。首次接触角要求的精度超过格证据时，用源几何连续扫掠复核。改变摆位后从新快照重算。

### 09 墙面窗口与画框

1. 把墙面矩形框列为候选，在框内指定一个两端面跨过墙厚的局部立方域，用 `geometry-check-cell-passage` 沿墙厚检查墙体空域，在邻近墙材上取对照。分别定位墙体、窗片或画框的材料选区。若返回未决路径，沿 `recheck.read` 查看路径中的格；若只是邻接预算不足，按 `retry_max_contacts` 追加预算。
2. 用截面连续性、局部厚度、框与墙的邻接以及背面几何区分窗洞、窗片和贴墙画框。若仍需源面连通证据，用外层 `include_diagnostics=true` 调用 `analyze_geometry_components`；区域语义由模型根据证据判断。
3. 如果墙体或玻璃没有建模，或两种解释在现有几何上无法区分，报告为未决并指出需要的观察方向或输入几何。

### 10 火箭与发射台对接

1. 在两件几何上分别找凸起、凹槽、支承面和入口候选。用不同高度的截面、表面高度与边界几何核对它们是否互补。`geometry-analyze-recesses` 的能力范围是向上开口的水平凹槽。
2. 配准点集由模型从已观察的轮廓或特征中提取，再交给 `geometry-match-planar-landmarks` 比较刚体平面配准。用轮廓、深度、侧隙和支承面筛除只在中心位置吻合的解，并保留仍成立的对称解。
3. 根据题面确定固定件、允许的自由度和装配顺序，以 `motion-check-translation` 检查显式指定的移动件、障碍与直线路径。该操作检查给定运动；`geometry-create-assembly` 建立层级关系。它们均不从几何自动推断机械配合。

## 选下一次调用

| 当前缺什么信息 | 调用与读回方式 |
| --- | --- |
| 组合查询留下具体未决格 | 先依据查询回执的 `frontier`、边界和停止原因定位未决格。需要查看空实分布时，使用 `include_diagnostics=true` 调用 `geometry-observe-cells`，并沿用同一快照、部件、切片与 Morton 地址。查看 `mixed`、`boundary` 和 `unknown` 格的实际 `size_m` 与状态。 |
| 未决格仍缺表面证据 | 使用 `include_diagnostics=true` 调用 `geometry-read-cell-surface` 读取指定叶格的裁剪面片。用 `next_offset` 续页并检查 `evidence.patch_coverage`。 |
| 组合查询预算用尽 | 查看覆盖、区间和停止原因。若有 `continuation_ref`，用 `resume_geometry_query` 追加预算。贯通、跨层及材料查询分别提供 `retry_max_contacts` 或 `pair_retry_action`。先区分格对尚未比较、树节点尚未读取和已读格的材料仍有歧义，再选择对应操作。 |
| 保存的叶格太粗且用户需要持久化细化 | `geometry-refine-region` 在指定局部盒 `region_m` 内用保存的几何重新判断边界格，`target_cell_size_m` 指定所需格宽。这是实例写操作，并需外层 `include_diagnostics=true`。后续读取绑定返回的新版本，核对 `met_surface_resolution`、`unresolved_boundary_leaves` 及 `unknown_volume_leaves`。单有父格占据标记时，重复细分不会增加证据。 |
| 两部件的材料间隙、相交或接触 | 测材料集合间距用 `geometry-measure-cell-clearance`，查交体积、接触维数用 `geometry-compare-cell-material`。核对选区材料界能否用于源几何，再用未取整的区间判断。包含或重叠时材料间距可为零，题面所需的两表面最近距离要另外测量。 |
| 截面、投影或面积 | 用 `geometry-measure-cells` 测局部轴的投影或指定高度的截面。已知目标面积时，用 `geometry-find-cell-sections` 搜索所需高度范围并复切候选段。需要原始网格的截面交线或表面积时，分别用 `geometry-measure-section`、`geometry-measure-surface-area`。 |
| 占地是否越界、边缘是否有足够净距 | 把物体和支撑面的选区交给 `geometry-compare-cell-footprints`。再用 `geometry-measure-cell-footprint-distance` 和参考线段的世界平面端点检查净距。两项测量各有独立的误差区间。检查整件家具时取完整部件。 |
| 独立取出或切开部件 | 已有部件 ID 用 `geometry-extract-part`。要保留平面一侧的体素材料时用 `geometry-clip-cells`，实例化后可在切面复测。需要封闭两份源网格时用 `geometry-split-part`。语义部件的界线需要额外的几何见证。用 `model-export-geometry` 的 `surface=source, mode=parts` 复核各部件当前三角面，用 `surface=voxel` 查看体素外壳。 |
| 整体绕指定点转动后复测 | 按题面或当前快照中已确认的几何基准确定世界枢轴 `pivot_m`。用 `geometry-rotate` 指定实体或装配 `ids`、世界轴 `axis`（x/y/z 或非零三维方向向量）和按右手定则计的 `angle_deg`（可用有符号小数）。用同一部件和 Morton 地址在前后两个步骤通过外层 `include_diagnostics=true` 调用 `resolve_region`。局部面片按回执中的 `rotation_axes` 变换（3×3 行矩阵或带符号的轴序号），再加 `translation_m` 得到世界位置。倾斜立方格返回的世界轴对齐包围盒可用于筛选候选，确认距离用实际格体或源面。 |

源面距离或阈值需要进一步求证时，`query_entity_relation` 的 `source_policy=adaptive_cells` 使用格界，并可读取源三角。它支持 `epsilon_m` 和 `threshold_m`。`voxel_only` 使用当前占据盒近似，`source_surface` 和 `source_topology` 用于明确的网格表面距离或拓扑，后者不接受 `epsilon_m` 或 `threshold_m`。配置 `triangle_budget` 时显式给出支持该预算的 `source_policy`。核对回执的证据来源，纯格试验只采用格证据。

写入时取当前 `history_read` 或上一条成功回执的 `state`，用 `world_version` 填 `base_version`，用 `revision` 填 `expected_revision`。跨版本复查分别记录观察使用的资产引用。需要把某格交给人核查时，`set_region_focus` 可将该地址与工作台共享。

## 按问题停止

- **找一个**。取得足以支持这个例子的完整证据链即可停，例如同一空区的外部入口、侧壁和底部材料。单条竖线能确认该线上的上下关系，整个底部的形状还需邻域证据。
- **找全部**。记录目标域、最小关注宽度和深度，以及观察能分辨的方向。每一处潜在区域都需得到验证或有依据地排除。达到指定格宽后仍可能有边界格容纳符合条件的特征，把这些格保留为未决。预算用尽可报告已确认的位置、剩余格地址和下一项观察。
- **判断阈值**。只要可靠上下界已经决定答案，即使部分格尚未展开也可以停。回报阈值、实际区间、单位和证据来源。

用户没有指定最小尺度时，可以先给出在实际格宽和观察域内的发现。只有覆盖和排除证据都成立时，才把结果表述为该域内的完整清单。
