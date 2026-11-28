# 用体素工具处理当前工程

需要从外形定位陌生对象且允许使用视图时，可用 `capture_view(entity_id, part_id, layout="sheet")` 取得同一快照、共用比例尺的带方向拼图。省略 `part_id` 可以观察整件或装配。若多个轮廓看起来相似，用 `geometry-select-cells` 对候选局部读取 `format="ascii"`，指定 `selection`、`slice_axis`、局部米制 `slice_m` 和 `depth`。按回执的首格中心、行列方向、格宽和图例定位。未读格与较粗边界格覆盖都需要补查。区分墙洞与挂画时，在框内沿墙厚检查宿主墙，另取旁边一块墙面作对照。

**候选多于精查名额时选格。** 能用连通分量加形状验证在预算内提取整件时，优先走该路径。所有候选都查得起时直接读格。需要按预算安排精查时，`geometry-prioritize-cell-regions` 默认用本地排序。例如只许在匿名房间里精查两格时，传入该部件的 `selection`、`goal="优先覆盖同一把椅子的座面、靠背和腿"` 和 `region_budget=2`。要试验 Jev 对粗格形状的选区能力且时限允许时，显式指定 `strategy="jev"`，将目标和匿名候选观察交给 Jev。对照时固定快照、候选、观察深度和精查名额。`candidate_depth` 决定在哪一层列候选，`observation_levels` 决定额外观察几层子格，设为 0 时只用格状态和范围。`max_nodes` 限制本次粗观察的节点读取。

先读 `result.status` 和 `result.strategy_used`。候选都查得起时，`all` 会保留全部候选。总数超过名额时，只有观测到几何结构的区域参加排序，数量见 `eligible_candidate_count`。其中有几何结构的都查得起时，`all_eligible` 直接给出这些区域，纯未知候选留在 `deferred_selection`。若超过名额的候选全都只有未知格，`insufficient_evidence` 表示缺少选区依据，按暂缓范围报告未决。遇到 `incomplete_observation` 可减少粗观察层数，遇到 `candidate_limit` 可选较浅的候选层或收窄输入选区。Jev 回退时按 `fallback_reason` 记录实际路径。

取得 `proposed` 后，将结果中的 `branch`、`step` 和非空 `selection` 交给 `geometry-select-cells`，提高 `depth` 读取证据，按实际精查的不同区域数扣减名额。跨层递归沿用总预算。保留推迟精查的候选和未读区域，预算耗尽时报告已覆盖的范围与未决项。确认对象身份或特征完整性时，还要核对局部形状、连通性或任务所需的其他几何见证。

需要把导入 GLB 的一个部件拆成可独立移动的实体时，先调用 `geometry-preview-split-components(asset_ref, part_id)`。它按共享源边识别壳体，并把封闭内腔归到所属实体。核对候选件数、局部范围和面数后，用 `geometry-split-components(base_version, entity_id, part_id, asset_ref)` 提交，再用回执中的子实体 ID 各自取景。若插脚、尾翼等局部特征与主体连成一件，转用下文的面区拆分流程。

本轮采用 `voxel` 模式。通过绑定工程的 MCP 搜索、描述和调用当前开放的操作。导入后用 `asset_ref` 实例化，与已有模型一起按 `branch` 和 `step` 核对位置。点、位移和角度要注明局部或世界坐标。

题面给出拆件时，每个独立运动的刚体使用对应文件或按 `part_ids` 筛选后导入的资产。实例化会放入资产包含的全部部件。`entity_id` 是实例名，`part_id` 可用于测量其中的部件。用各自的导入变换还原原位，在同一快照核对固定件与运动件。刚体内部只用于找特征的子区域可以共用一个实例。

工具报告部件名不存在时，读取该实例的 `asset_ref`，用 `list_geometry_parts` 核对可选的 `part_id`，再重试。每个实例的可选部件由其资产决定。

检查完整占地是否越出支承面、或测量越界面积时，确认实例与部件后，第一项几何测量用 `geometry-query-projection-containment`。选择被测实例的 `part_ids` 和支承实例的 `container_part_ids`。它用已存三角面比较完整投影，保留孔洞，返回 `contained`、越界面积和越界点。任务要求比较指定格选区，或只能使用占据格时，用 `geometry-compare-cell-footprints` 取上下界。

从 `import_model` 或 `list_geometry_parts` 读取部件的粗层几何摘要。`prismatic_profile_summary` 给出等厚轮廓的轴向、厚度和环数。`radial_bounds` 给出经网格验证的同心内外球。中心 `center_m` 使用资产局部坐标。距中心小于 `inner_radius_m` 的点在材料内，大于 `outer_radius_m` 的点在材料外。测量靠近球壳的接触或开口时，把候选位置限定在仍可能含边界的区域。调用 `geometry-measure-section` 时工具会自动利用可用的界限筛选索引面；回执中的 `radial_pruned_nodes` 记录球界剪掉的节点数。

要求网格体积时，用 `geometry-measure-volume` 对选定部件积分一次，核对 `status`、`geometry_basis`、壳体闭合及体积区间。要求保留曲面的平面裁切时，用 `geometry-split-part` 指定资产局部切面及 `keep_side`，从新快照以 `model-export-geometry(surface="indexed", verify_mesh=true)` 导出并核对封口。两项操作在 voxel 模式使用已存索引面。

多个拆件共享贯穿孔、边框或嵌件轮廓时，先取宿主和附件的截面，确认原始外环、内环、厚度和基准。对等截面的直棱柱，搜索 `geometry-edit-linked-profiles`。首次用 `members` 将每个角色绑定到当前 `entity_id`、`asset_ref`；`owner_id` 选一个绑定实体保存参数。两个正交轴用世界坐标表达。`binding.rings` 中的 `part_id` 指成员角色，`ring_index=0` 是外环，后续是按平面界限排序的孔。`extrusions` 为宿主和附件指定各自的外环及孔，可共同引用同一个环。等面积圆使用 `circle_source`，同心内缘可用 `radial_offset_m`。按宽度移动整个实例用 `translations`，固定基准用系数 0；局部轮廓居中用 `move_factor`。调用后查 `rebuilt_entities` 和 `translated_entities`，复测孔内、孔旁实材和装配界面。再次修改只需传当前版本、原 `owner_id` 和新参数。复用已验证的固定件证据时核对其几何与相对位姿。

在已有单部件实体上移动一个平面时，从局部边界格取得候选面编号，用 `geometry-inspect-planar-patch` 核对相连面片、面积和向外法线。将同一 `seed_face_id`、`asset_ref`、当前 `base_version` 及沿法线的有符号位移传给 `geometry-offset-planar-patch`，在原实体的新快照复测。多部件输入应先独立导入需要编辑的部件。若需要由格投影生成独立资产，`geometry-extrude-cells` 用 `branch` 和 `step` 选择输入快照，所得资产可另行实例化。

已有同一快照、同一部件和同一测量量的结果时，先对照题目容差。闭合网格的体积已达标，就引用该回执继续做下一问。再次遍历全件取体素体积区间，适用于题目明确要求比较两种表示，或先前结果仍缺少独立几何证据的情况。

需要一个闭合部件在指定平面两侧的体积时，给 `geometry-measure-volume` 提供单一 `part_id`、资产局部 `plane_point_m` 和 `plane_normal`，读回正、负半空间体积区间。用这两个量判定有界容器的内外体积时，要先用支撑坐标证实其余每个容器面都包住整个部件。记录实际正间隙及测量容差，可区分数学上的相切和题目容差内的近接触。

轴向极值或枢轴需要亚格精度时，`geometry-locate-cell-anchor` 的轴规格可选 `basis="indexed_surface"`。排序最短表面距离时选 `geometry-measure-cell-clearance(metric="indexed_surface")`，读两侧见证和距离上下界，区间分开即可停止。表面距离接近零时，另按题意核查材料包含、面接触或穿入。

导入时请求 `local_refinement`，先用资产局部坐标框住会影响结果的区域。voxel 模式在建树前核对范围。任务本身要求整件达到某个格宽时，可在 `local_refinement` 内显式给出 `scan_scope="whole_part_refinement"`，并按回执核对实际达到的格宽。

按[主工作流](../SKILL.md)保存后续要用的事实。通过 MCP 直接使用本页时，取得关键测量后用 `project-save-finding` 按稳定编号保存选区、快照上的观察、未决解释和原回执的 `execution_id`。继续该任务时用 `project-list-findings(branch, step)` 读回。局部查询未决时，先从仍可能改变判断的分支选择下一次观测。

- 导入变换用于还原原始装配位置。若只需定位查询范围，可将已有包围盒按当前快照的位姿变换到目标坐标系。批量摆位前，先核对一个基准状态下两件的实际参考点与题定偏移。测尺寸、间距、初始角和枢点时使用当前快照上的相关选区，记录部件、方向及区间。有多个候选物体时，先验证它们与题意的关系。给距离排序需要可分开的上下界。
- 用 `geometry-locate-cell-anchor` 定位部件边界上的基准。逐轴指定部件、选区及支撑方向，例如地板在两个水平方向的前沿、左沿与竖直方向的上沿。核对各轴世界坐标区间，达到所需容差后将绑定快照的 `pivot_evidence` 用于旋转。在新快照验证同一枢点和一个离轴点的位置。只有候选区间时，报告其对旋转结果的影响。
- 报告相对位置时，两个点须来自同一快照、同一坐标系。沿每个指定方向直接用两点坐标相减；若被测点为区间 [a,b]、参照点为 [c,d]，位移范围为 [a−d,b−c]。表格、方向和正文统一使用这一次的差值。整体旋转后，用旋转后的房间方向核对相对位移，并用新快照上的世界坐标核对刚体变换。
- 同一批已知资产和位姿用 `model-instantiate-geometry-assets` 写入，指定父件和坐标空间。用回执的 `state.revision`、`state.world_version` 衔接后续写入。完成一组装配后，按设计约束复测位置与尺寸；遇到版本冲突再读取历史。导入预算不足时参考失败回执给出的格宽，并标明调整后能支持的精度。

- 定位时可用 `geometry-locate-bounds(entity_id, part_id)` 读取当前快照的资产局部与世界包围盒。它用于找范围，接触、间隙和精确支撑点需要另外取证。把候选高度带或接口位置转成资产局部 `local_box_m`，用 `geometry-select-cells` 的浅层 `depth` 取得可复用的 `selection.regions`。不知道位置时，可从根以深度 1–3 粗查，选出有关分支后再提高深度。局部盒向外覆盖到粗格，可能包含邻接部分。
- MCP 的选格、分组、分层与综合格测量默认 `scan_scope=local`。已有候选选区时，把返回的整个 `selection` 对象传入 `geometry-measure-cells`；已知候选盒时，也可直接传部件选区、`local_box_m` 和 `depth`。深度限制会影响可证精度，查看回执的区间。测一个轴向格截面可用 `measure="section"`、`axis` 和 `slice_m`。批量查询先在一个候选上核对参数和坐标系。题目确需整件统计时，按工具定义选择相应的 `whole_*` 目标，并在 `source_message` 说明所需的整件量。完整运动和碰撞使用专用工具覆盖所要求的行程。
- **对象层拆分。** 只有任务需要部件独立命名、移动或组织装配时才拆对象。先结合视图、截面和格证据提出语义候选，再用源面证据核验候选边界。`analyze_geometry_components(asset_ref, part_id)` 返回共享顶点连通关系，不负责判断哪个区域是插脚、尾翼或主体；若网格整体连通，不能据此推断没有独立语义部件。用 `geometry-read-cell-surface(entity_id, part_id, depth, morton)` 从候选边界叶读取源面 ID，再通过外层 `include_diagnostics=true` 调用 `geometry-inspect-surface-region(asset_ref, part_id, face_ids)`，检查面片连通、边界环、邻面和完整性。证据完整后，调用 `geometry-detach-surface-region(base_version, entity_id, part_id, asset_ref, new_entity_id, face_ids)`；非平面接口只有在有明确依据时才提供 `interface_triangles`，并在记录中标明推定封口。拆分会写入新几何版本，逐次使用最新 `world_version`、`asset_ref` 和 `part_id`。需要显式父子层级时，调用 `geometry-create-assembly` 建立装配，再对每个部件调用 `geometry-reparent-entity(..., parent_id=assembly_id, keep_world=true)` 保留世界位姿。用 `geometry-list-children`、当前快照和 `model-export-geometry(surface=source, mode=parts, verify_mesh=true)` 核对层级、位置及闭合性。
- **数据层细化。** 粗查与细查优先使用只读的 `geometry-select-cells(selection, local_box_m, depth)`。把粗查回执的 `selection.regions` 传回该工具并提高 `depth`，仅扩展相关分支。只有局部边界格仍影响任务结论，且需要把更细格宽保存到当前实例时，才通过外层 `include_diagnostics=true` 调用写操作 `geometry-refine-region`。参数使用当前 `base_version=state.world_version`、`entity_id`、`part_id`、当前 `asset_ref`、资产局部的 `region_m=[[xmin,ymin,zmin],[xmax,ymax,zmax]]` 和目标 `target_cell_size_m`；按预算需要设置 `max_child_tests` 与 `max_triangle_tests`。`include_diagnostics` 属于 MCP 外层选项，不放进工具参数。调用后读取新 `state` 与 `asset_ref`，检查 `met_surface_resolution`、`unresolved_boundary_leaves`、`unknown_volume_leaves`、`visited_nodes` 和停止原因，再用新版本复算受影响的查询。只读选区细查与写入几何细化分别记录，不能把前者的访问量减少归因给后者。
- **配合两轮。** 第一轮提出配合对象、局部区域和基准特征候选，把语义识别保留为假设；用 `geometry-fit-cell-datum`、`geometry-match-cell-features` 或 `geometry-match-section-contours` 核对坐标、误差与未决区域。第二轮按已核实的特征对应求姿态，检查终态间隙、接触或穿入及完整运动路径。只细化会改变结论的区域，复算通过后再提交变换。对象层拆分解决部件身份与装配层级，数据层细化解决同一部件内部的局部格精度，两者分别计量。
- 识别有歧义的局部形状时，将中性编号绑定到当前快照的选区。视图或截面可提出候选。选取候选解释预测不同的位置与方向去查，例如薄件背后的基体是否连续。可在邻近、已识别的基体材料上做同方向对照。按编号记录实际观测。若几何上仍有多种解释，报告能确定的结构并保留用途未决。
- 粗查定位后，将候选本身的资产局部 `local_box_m` 和若干 `positions_m` 传给 `geometry-track-cell-layers`。先比较盒子与部件包围盒在三个方向的跨度。若几乎重合，局部识别可改取穿过候选的索引截面，或只框入候选及一小块对照区。`detail=summary` 压缩回执，遍历范围仍由选区决定。看薄件外形可选 `state=boundary`。层间投影重叠只提供对应候选。查开口时将 `geometry-check-cell-passage` 的局部域限定在候选内部，两端跨过基体厚度，读回已知空格路径或待补证格。若选区同时含嵌入件，阻断只说明组合在此处不通。可用横截面或有独立几何依据的基体选区确认阻挡物的归属。
- 测占地、截面用 `geometry-measure-cells`。要求体积精度时，将可接受的区间总宽 `tolerance_m3` 传给 `geometry-bound-cell-volume`。按目标面积反查高度用 `geometry-find-cell-sections`，用 `priority_recheck` 定位对候选高度带影响最大的边界格。测两材料集合间距用 `geometry-measure-cell-clearance`，区分接触维数用 `geometry-compare-cell-material`。只取得距离下界时，核对两侧实格见证。区间分开即可给出排序。
- 判断两个部件是否接触、穿墙或互相干涉时，先查当前位姿下已有的实体包围或材料分离证据。若已证明有严格正间隙，引用回执即可结束该对检查。需要新证据时调用 `geometry-compare-cell-material(measure="intersection")`。返回的分离轴和保守间隙下界可用于排除穿入；题目要求精确净距时另行测量。
- 体积、材料间距和连续转动都可续查。收到 `continuation_ref` 后调用原工具，传最新引用和本页预算。转动还可传 `focus_angle_deg`，角度相对于快照姿态。叶格读尽时，记录回执中的局部盒、格宽、剩余误差或运动角窗。如需补建，在测量副本的 `import_model.local_refinement.regions` 中给出部件、同批资产坐标的 `region_m` 和 `target_cell_size_m`。核对导入回执中实际达到的格宽与预算，再恢复原位姿复测。
- 测量依赖特征身份时，先核验宿主几何。例如找与地板相接的墙洞，在支承高度检查各候选墙自身的材料中断和两侧连续墙段，标出每面墙的已证开口、可排除区域或未决区域。高处的框和贴墙板都可能出现在完整墙底上。按宿主内侧取已证开口的有限线段，使用同一快照的占地边缘测距。题定线段可直接用 `geometry-measure-cell-footprint-distance`；自行给定的端点只支持对该线段的距离。
- 墙、地面和被测物各有可独立选取的完整部件时，用 `geometry-measure-cell-opening-distance` 检查落地开口与净距。传入 `wall`、`floor`、`subject`，指定墙法向轴、内侧和容差，题面有距离要求再传 `threshold_m`。可在导入时用 `projection_grids` 建墙底的 `lower_support`、地板顶的 `upper_support` 和物体的 `projection` 格。若缺格，可传 `indexed_grid_pitch_m` 从这些部件的完整索引面补算，核对端点、距离区间和最近点。对于单一网格中的局部特征，沿墙厚和支承高度取索引截面。若题目只问归属，候选处与邻近对照区的材料是否连续就是判别证据。
- 验证轴对齐支撑面接触时，为两个部件分别导入相应方向的 `lower_support` 或 `upper_support` 格。用 `geometry-measure-cell-support-contact` 比较世界支撑高度和支撑面格内交面积。只有两个高度被精确界定为同一平面且内交面积下界为正时才报告面接触；其余情况按高度差和面积区间报告未决或分离。斜面接触及整形体穿入需另查。
- 测有厚度的板件夹角时，在每件上选一块足够宽的单侧平面区域，避开棱边、侧壁及另一面，再用 `geometry-fit-cell-datum` 或 `geometry-measure-cell-datum-angle`。核对选区覆盖、平面假设、方向误差和夹角区间。实际移动后从新快照复测。用 `motion-check-cell-rotation` 或 `motion-check-cell-translation` 检查给定运动，保留穿入见证和未决路径段。
- 证据已经决定阈值、排序或所需精度时停止。一个穿入见证可以证明受阻。声称全程通过要覆盖整个行程。预算用尽时依回执续查，只展开会改变结论的候选域，并复用同一快照上的成功测量。已读最细格仍无法区分时，报告区间、缺少的证据和未决范围。
- 跨过长度或角度容差时，用 `geometry-measure-section` 取与平面相交的候选三角形，检查闭环和面积状态。铰接件可用截面的窄边中点和把手位置辨认铰边。若输入已处于非零角度，从截面和固定基准求出当前姿态在题定角系中的角度，传入 `motion-check-rotation.reference_angle_deg`，用同一角系填写 `angle_range_deg`。这样可从原始快照验证整个行程，保留接触端点和穿入开区间。题目要求保存另一姿态时，再单独提交该次编辑。
- 连续转动续查时，核对同一部件对相邻两页的未决角窗、穿入见证数和分辨率极限。收到 `result.followup_hint` 时，读取 `pairs[].next_action`。局部选区按 `inspect_resolution_examples_in_selected_regions` 检查原选区内触及精度极限的格。整件收到 `consider_indexed_part_sweep` 且题目允许读取索引面时，在同一快照用 `motion-check-rotation` 核验未决部件对。若限用体素，保留仍未决的角窗。
- 索引面扫掠可传 `followup_strategy="local"` 取得下一次观察建议。需要比较 Jev 的选择且时限允许时用 `followup_strategy="jev"`。角度根精度或斜投影舍入导致未决且 `result.followup.status` 为 `proposed` 时，按 `strategy_used` 记录实际路径，在同一工程执行 `next_call` 并沿用其中的快照参数和诊断工具标志。沿转轴调查障碍物的表面层位，可以定位适合取截面的高度。垂直转轴的截面可以提供候选接触边或角点。核对截面是否覆盖决定接触的实体范围，再用有符号距离夹逼临界角。报告全部重叠区间须覆盖剩余部件、高度和角程。只有局部证据时保留未决区间。
- 整件直线运动要求末端面承托，或待判间隙小于现有格宽时，直接调用 `motion-check-translation(displacement_m=…)`。工具先用占据包围盒核验整段行程，可能相交时沿完整部件的面索引检查候选区域。读取 `complete`、`penetration`、`first_boundary_contact_t_exact`、`end_support_contact` 和 `support_witness`。题目要求纯格区间或仅检查已选局部格时，用 `motion-check-cell-translation(delta_m=…)`。
- 完整扫掠已覆盖终点且带有承托见证时，提交运动后核对资产版本、相对朝向、两端位姿和固定件。提交的轨迹与回执验证的一致，就引用该回执并读取导出件核对终态。只有实际轨迹、几何或误差要求改变，才需要重新检查对应部分。
- 对接时，用 `geometry-survey-surface-levels`（诊断）定位凸起和凹槽所在高度，在各自内部取截面。用 `geometry-match-section-contours` 核对每组轮廓的包含与最小侧隙，按同一枢轴施加刚体变换。终态槽底余量由插入深度与槽底的几何位置核对。
- 这些精测在 voxel 模式按 `indexed_only` 执行。核对 `geometry_reads` 内的索引面读取数、源字节与解码次数。旧资产缺少坐标索引时，可用 `model-prepare-surface-index` 显式补建一次，另记这次读取成本。预算不足时保留未决结果。
- 用 `model-export-geometry` 导出已验证快照。导出多个完整实体时用 `entity_ids` 列出这些实例，省略 `part_ids`。只导出一个实体内的部分几何时，再用 `part_ids` 筛选。保留三角面和刚体位姿时选 `surface=indexed`、`mode=parts`。交付体素外壳时选 `surface=voxel`。每次 `call_tool` 用 `source_message` 简述对象和要核验的事实。
