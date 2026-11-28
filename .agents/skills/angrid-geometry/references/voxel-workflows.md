# 用体素工具处理当前工程

本轮采用 `voxel` 模式。通过绑定工程的 MCP 搜索、描述和调用当前开放的操作。导入后用 `asset_ref` 实例化，与已有模型一起按 `branch` 和 `step` 核对位置。点、位移和角度要注明局部或世界坐标。

- 导入变换用于还原原始装配位置。测尺寸、间距、初始角和枢点时使用当前快照上的格选区，记录部件、方向及区间。有多个候选物体时，先验证它们与题意的关系。给距离排序需要可分开的上下界。
- 用 `geometry-locate-cell-anchor` 定位部件边界上的基准。逐轴指定部件、选区及支撑方向，例如地板在两个水平方向的前沿、左沿与竖直方向的上沿。核对各轴世界坐标区间，达到所需容差后将绑定快照的 `pivot_evidence` 用于旋转。在新快照验证同一枢点和一个离轴点的位置。只有候选区间时，报告其对旋转结果的影响。
- 报告相对位置时，两个点须来自同一快照、同一坐标系。沿每个指定方向直接用两点坐标相减；若被测点为区间 [a,b]、参照点为 [c,d]，位移范围为 [a−d,b−c]。表格、方向和正文统一使用这一次的差值。整体旋转后，用旋转后的房间方向核对相对位移，并用新快照上的世界坐标核对刚体变换。
- 同一批已知资产和位姿用 `model-instantiate-geometry-assets` 写入，指定父件和坐标空间。用回执的 `state.revision`、`state.world_version` 衔接后续写入。完成一组装配后，按设计约束复测位置与尺寸；遇到版本冲突再读取历史。导入预算不足时参考失败回执给出的格宽，并标明调整后能支持的精度。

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
