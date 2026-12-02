# AnGrid 现在的实际架构

打开安格，中间是三维场景，左边是操作历史，右边是工程 AI。这三个区域指向同一个工程。人在中间点中一把椅子，AI 能按对象编号去查这把椅子；AI 把它移走，人能点回左边的历史，看它原来放在哪里。下面这张图画的是现在运行这套工作台的程序。[工作台实机画面](../../../docs/media/rocket-workbench.jpg)

![AnGrid 实际架构：工作台和工程 AI 通过同一后端处理几何，工程状态与执行记录用于回放和验收](AnGrid实际架构.svg)

[打开放大图](AnGrid实际架构.svg)

| 顺着总图讲到这里 | 打开这张分图 | 想弄清的问题 |
| --- | --- | --- |
| 提交题面后 | [规划、求解与独立复核](04-架构详图与清单/规划求解与独立复核.md) | 三个角色各自收到什么？谁能改模型？首轮缺证怎样退回？ |
| Codex 选择下一项操作时 | [工具检索、实测与完整的 96 项清单](04-架构详图与清单/工具怎么检索与调用.md) | 三个 MCP 入口怎样找到几十项操作？赛题连接和普通连接能搜到什么？ |
| 一个工具说“查这把椅子的这个格”时 | [工程数据结构](04-架构详图与清单/工程数据结构.md) | 对象、部件、格地址和原三角面怎样对应？椅子挪动后，哪些字段改变？ |
| 屏幕上出现选区或首次接触角时 | [可视化与回放](04-架构详图与清单/可视化与回放.md) | Three.js 用哪份快照画模型？高亮、测量线和运动姿态从哪条回执来？ |

## 一道题从哪里进去，谁来决定下一步？

人在网页上导入 GLB，提交题目。导入器读取模型里的部件、三角面和坐标变换，工程给场景里的物体分配稳定编号。每个物体的形状存在它自己的坐标里，工程另记它摆在房间里的位置和朝向。立方格也建在局部几何上，边界格可以按索引找回原三角面。所以移动整把椅子只需更新它的摆放；之后要精查某条椅腿，原来的形状和格地址依然可用。[模型导入与多尺度表示](../03-AnGrid的具体实现/03-GLB导入与多尺度表示.md)

运行一道比赛题时，拆题 AI 先根据题面和工程概况列出要交付的结果、参照物和验收条件。确认清单后，求解端启动 Codex，由它选择工具、组织参数、根据返回结果决定下一步。Codex 通过 MCP 接入安格：可以先查有哪些工具，再看参数说明，最后发出具体调用。遇到匿名几何、候选区域很多时，还可以让 Jev 帮忙选先看哪一片。这个选择决定调查顺序，距离、接触与碰撞仍由后面的几何计算给出。[拆题入口](../../../angrid/agent/planner.py) · [求解运行时](../../../angrid/agent/runtime.py) · [MCP 适配器](../../../angrid/transport/mcp.py) · [Jev 候选选择](../../../angrid/agent/jev_choice.py)

## 人和 AI 的操作在哪里汇合？

这里容易混在一起的是三个数字：**3 个 MCP 入口，96 项已注册的业务操作，每次搜索默认最多返回 6 个候选**。比如问“开门会碰到椅子吗”，普通连接可以把 `door swing` 扩成旋转运动词，先列出格旋转检查；赛题连接用字面目录词检索，同样两个词在实测中返回空列表。找到合适的操作后，AI 再看它需要哪些对象、转轴和角程，最后才执行。默认 `voxel` 档能搜到 68 项，显式展开诊断后是 72 项；`full` 档对应 86 和 96 项。Jev 挑候选空间区域是在具体几何操作里发生的，工具目录本身按词项和规则排序。[完整工具清单、可见范围和检索例子](04-架构详图与清单/工具怎么检索与调用.md)

浏览器直接访问本机 HTTP 工程服务，MCP 也把 Codex 的工具请求送到这个服务。服务先按工程找到会话（代码里叫 `Session`），再把调用分给实际的处理函数。**工程和分支、步骤决定“对哪一份状态做”，工具名和参数决定“做什么”。** 需要查空间，就读对象包围盒、局部格或索引面；需要移动对象，就更新位姿；需要查一整段开门运动，后端有连续碰撞算法。03 里说的“指令集”在这里落地：选区和对象编号可以传给后续操作，常用的几何计算也封装成工具，让 AI 一次调用。[HTTP 工程服务](../../../angrid/transport/server.py) · [会话与工具分派](../../../angrid/application/session.py) · [工具目录](../../../angrid/protocol/tools.py)

## 这里的“原子操作”究竟是哪一层？

我希望换一道题还能复用同一组动作。比如“移开挡门的椅子”，拆开来包括认出对象、取参照、查一片区域、求位移、写入新姿态、在新状态重测。下面三层分别回答**怎么拆题、什么可以单次提交、几何是怎么算的**。设计文档把可单测的内核动作列成了 **13 组输入输出契约草案**。下表内核行与这 13 组逐项对应；“现有落点”给出可以定位的实现或相近业务入口，具体支持的姿态、几何表示和精度以该入口的契约为准。[内核原子与逐项验收](../../../docs/体素原子操作与赛题验收规划.md) · [原子与任务级工具的设计分层](../../../competition/立方体世界模型与Jev十题理想解题设计.md)

| 层次 | 动作 | 输入 → 输出，以及怎样接下一步 | 现有落点举例 |
| --- | --- | --- | --- |
| 概念 | 找对象、选局部、核验 | 从题面取运动件、障碍物、参照及容差 → 得到要验证的几何命题，决定先量哪一项。 | [第 08 题题面与参照](../../../result/task08/题08.md) |
| 工程 | 捕捉状态、单次提交 | 从第 3 步取当前版本、实体及位移 → 写入一项 `translate`，产生第 4 步；同一写请求重试可复用回执。 | [Session 的检查与提交](../../../angrid/application/session.py) |
| 工程 | 用快照做一次查询 | 分支、步骤、对象和测量参数 → 结果、证据及执行编号。一次查询里可以遍历许多节点，通常不改变世界版本。 | [HTTP 执行日志](../../../angrid/transport/call_log.py) |
| 内核 1 | 读格、展开已有下级 | 资产、部件、深度及 Morton 地址 → 返回实际覆盖这里的格、状态和可读子格。原树只有粗叶时保留实际分辨率。 | [格与地址](../../../angrid/geometry/assets/voxel_assets.py) |
| 内核 2 | 裁选、集合运算 | 空间范围或两个兼容选区 → 可继续传递的交、并、差选区。当前格集合工具要求同一实例和部件。 | `geometry-select-cells`、`geometry-combine-cells` |
| 内核 3 | 取邻居 | 给定格和邻接规则 → 找相接的格。当前格分组采用共用正面积面，粗细格相接也要处理。 | `geometry-group-cells` |
| 内核 4 | 沿允许的格状态扩张 | 限定范围、入口和出口 → 寻找面相邻的空域通路，给出贯通、阻断或未决。 | [限定域通路](../../../angrid/geometry/queries/cell_passage.py) |
| 内核 5 | 求方向支撑 | 选区和指定方向 → 该方向的极值范围，再由两端推得中心或锚点。 | `geometry-locate-cell-anchor` |
| 内核 6 | 投影、切片 | 区域与平面 → 整体投影覆盖，或仅平面切到的区域；求面积时需区分两者。 | `geometry-measure-cells`、[轴向切片](../../../angrid/geometry/queries/cell_slice.py) |
| 内核 7 | 累计度量与矩 | 不重叠的材料格 → 汇总已知体积及不确定体积贡献。设计还讨论几何矩；此处可直接核对的是体积区间。 | [体积上下界](../../../angrid/geometry/queries/cell_volume_bounds.py) |
| 内核 8 | 求格对距离界 | 两个带位姿的格及比较对象 → 下界、可取得的上界与见证。足够远的分支可整支排除。 | [格对间隙](../../../angrid/geometry/queries/cell_clearance.py) |
| 内核 9 | 检验局部平面 | 边界格及范围 → 候选法向、拟合误差与退化标志，可再与另一方向比较。 | [格基准拟合](../../../angrid/geometry/queries/cell_datum.py) |
| 内核 10 | 建立和换算参照系 | 选定的原点、方向、姿态及点或平面 → 在另一个坐标系表示同一几何量。 | `geometry-transform-datum` |
| 内核 11 | 应用刚体位姿 | 实体、枢轴、轴、角度或平移 → 新位姿。部件内部几何关系可保留，外部间隙要按新位姿复查。 | `translate`、`geometry-rotate` |
| 内核 12 | 求姿态区间的保守包围 | 活动物体、障碍物与一段角程 → 排除整段、缩小候选或留下未决角段，供下一步补证。 | [格旋转扫掠](../../../angrid/geometry/motion/cell_rotation.py) |
| 内核 13 | 写入区域占据 | 局部切平面、保留侧和选区 → 新格资产、变更范围。只细分跨面的格，随后实例化才能测新物体。 | [格裁切](../../../angrid/geometry/editing/cell_clip.py) |

最容易演示的组合是「造一个 3×3×3 方块堆 → 选顶层 → 上移两格」：`generate_stack` 造出 27 个实体；`select_top` 交出 9 个 ID，世界版本仍为 1；`translate` 接这 9 个 ID 上移 0.5 m，世界版本变为 2。换到开门题，`motion-check-rotation` 在 AI 面前也是一次调用，但内核要检查高度、旋转投影、临界角和未决区间。96 是**可调用业务操作**的数量，其中既有简单动作，也有这样的复合算法。[方块堆三步原始记录](../../../examples/m1/three_steps.json) · [旋转扫掠实现](../../../angrid/geometry/motion/rotation_sweep.py)

## 现在注册了哪些业务工具？

这张清单列全当前注册表 **96 项**。代码分为 geometry 75、model 8、motion 4、project 4、history 4、view 1；为方便翻阅，把 geometry 再按任务拆成四张小表，工程、历史和截图合在一起。每一行都使用可以原样搜索的操作 ID。“两档”表示 voxel 与 full 均提供，“诊断”表示还需显式打开 `include_diagnostics`；两档可能对同一操作的数据来源作不同限制。例如 voxel 档的索引面操作要求 `indexed_only`。[工具注册表](../../../angrid/protocol/tools.py) · [MCP 各档可见范围和实测](04-架构详图与清单/工具怎么检索与调用.md)

### 工程、历史和视图（9 项）

| 工具 ID | 一次调用能做什么 | 可见范围 |
| --- | --- | --- |
| `project-save-finding` | 把结论、结构化测量和证据调用编号保存到当前快照。 | 两档 |
| `project-list-findings` | 查询工程内已保存的结论及其证据编号，可指定分支或步骤。 | 两档 |
| `history_read` | 读取会话状态、分页调用摘要或指定步骤的详情。 | 两档 |
| `capture_view` | 渲染指定快照的正交 PNG 视图，可隔离实体或部件。 | 两档 |
| `history_undo` | 在活动分支撤销一次已记录的几何或选区变化。 | 两档 |
| `history_redo` | 恢复活动分支上的下一次几何或选区变化。 | 两档 |
| `history_switch` | 切换分支并恢复该分支保存的编辑位置。 | 两档 |
| `create_project` | 在共享工作区建立一个新的空工程。 | 两档 |
| `branch_project` | 由指定分支和步骤创建独立的工程副本。 | 两档 |

### 模型与资产（8 项）

| 工具 ID | 一次调用能做什么 | 可见范围 |
| --- | --- | --- |
| `model-export-posed-glb` | 对源场景指定根和后代应用共同刚体变换后导出完整源 GLB。 | 仅 full |
| `generate_chair_asset` | 创建由六个部件构成的参数化椅子候选资产。 | 仅 full |
| `read_geometry_asset` | 读取资产清单，或按格地址查看节点、子格与相关表面信息。 | 仅 full，诊断 |
| `import_model` | 将允许的二进制 glTF 模型导入为保留部件的体素八叉树资产。 | 两档 |
| `model-prepare-surface-index` | 为已有资产准备可供索引读取的面片坐标，复用已建索引。 | 两档 |
| `instantiate_geometry_asset` | 将一个资产放入工程，创建可追溯的场景实例。 | 两档 |
| `model-instantiate-geometry-assets` | 一次将多个资产实例按给定放置参数加入场景。 | 两档 |
| `model-export-geometry` | 从指定历史快照导出 GLB，支持按部件或装配提取几何。 | 两档 |

### 连续运动（4 项）

| 工具 ID | 一次调用能做什么 | 可见范围 |
| --- | --- | --- |
| `motion-check-cell-rotation` | 用格证据连续检查一组刚体绕枢轴旋转时与固定对象的关系。 | 两档 |
| `motion-check-cell-translation` | 用格证据连续检查组选区直线平移中的接触或穿入。 | 两档 |
| `motion-check-rotation` | 对选定部件执行连续旋转检查，给出接触、穿入及未决角段。 | 两档 |
| `motion-check-translation` | 对沿直线移动的实体或部件执行连续运动检查，报告接触及覆盖情况。 | 两档 |

### 几何：实例、共同状态与装配

| 工具 ID | 一次调用能做什么 | 可见范围 |
| --- | --- | --- |
| `generate_stack` | 在空世界中生成规则的立方块堆。 | 两档 |
| `select_top` | 按世界 Z 高度选出并列最高的实体。 | 两档 |
| `select_ids` | 用给定实体 ID 替换当前选区。 | 两档 |
| `translate` | 按世界坐标的位移向量平移指定实体，保留原形状与朝向。 | 两档 |
| `geometry-rotate` | 使指定实体及其后代绕共同的世界轴、枢轴旋转。 | 两档 |
| `state_read` | 读取某个历史步骤的世界、选区和调用记录。 | 两档 |
| `resolve_region` | 由实体、部件和格地址解析局部范围、世界范围和下级地址。 | 两档，诊断 |
| `set_region_focus` | 把某一快照上的区域设为人和 AI 共享的关注区域，或清除指认。 | 两档 |
| `read_region_focus` | 读取共享关注区域，并判断它是否仍对应指定快照。 | 两档 |
| `list_geometry_parts` | 分页列出稳定部件 ID、几何范围、格索引和三角面等信息。 | 两档 |
| `geometry-locate-bounds` | 利用已存体素范围和姿态，对实体或部件给出粗定位包围盒。 | 两档 |
| `query_entity_bounds` | 读取源几何和占据格的局部、世界包围盒，装配可汇总后代。 | 仅 full |
| `geometry-create-assembly` | 创建带局部位移的装配节点。 | 两档 |
| `geometry-reparent-entity` | 更换实体的装配父级或移回世界根，默认保持世界位置。 | 两档 |
| `geometry-list-children` | 列出装配的直属子项或世界的根实体。 | 两档 |

### 几何：距离、投影、截面与配准

| 工具 ID | 一次调用能做什么 | 可见范围 |
| --- | --- | --- |
| `query_cube_clearance` | 求世界坐标点到版本 1 精确立方块表面的有符号距离。 | 仅 full |
| `query_scene_distance` | 给出点到场景占据格并集的距离区间。 | 仅 full |
| `query_entity_relation` | 检查两个实体或部件的距离区间及占据关系。 | 仅 full |
| `query_point_to_part` | 在八叉树引导下测量世界坐标点到部件三角面的距离。 | 仅 full |
| `resume_geometry_query` | 用续查标识继续原快照上受预算限制的点距或对象对查询。 | 仅 full |
| `geometry-transform-datum` | 在世界与对象坐标系间换算点、方向、轴或平面。 | 两档 |
| `geometry-solve-translation` | 解出沿指定世界方向的位移，使移动点达到要求的点面偏距。 | 两档 |
| `geometry-measure-constraint` | 计算两个已声明几何基准之间的距离或角度残差。 | 两档 |
| `geometry-match-planar-landmarks` | 在两组无序平面点间寻找对应关系、旋转和平移，报告歧义。 | 仅 full |
| `geometry-match-cell-features` | 用两组格特征提议一个平面刚体配合姿态及各特征的对应关系。 | 两档 |
| `geometry-match-section-contours` | 匹配两组水平截面的闭合轮廓，核验共同刚体变换后的包含关系。 | 两档 |
| `geometry-measure-projection` | 将选定部件正投影到一个平面，计算去重后的覆盖面积。 | 两档 |
| `geometry-query-projection-containment` | 检查一个部件的整个投影是否被另一投影包含。 | 两档 |
| `geometry-measure-projection-distance` | 测量一个实体或部件的 XY 投影到指定二维线段的距离。 | 仅 full |
| `geometry-derive-equal-area-profile` | 从简单平面多边形推导等面积的解析圆或正方形。 | 仅 full |
| `geometry-measure-volume` | 计算单部件或实例部件并集的材料体积，依据可用的材料或壳证据。 | 两档 |
| `geometry-measure-surface-area` | 累加指定部件的三角面，求其表面积。 | 仅 full |
| `geometry-measure-section` | 求部件与平面的交线，覆盖与闭合条件满足时报告材料截面积。 | 两档 |
| `geometry-find-section` | 从已夹住目标截面积的两个平面偏移之间，寻找一个符合要求的截面。 | 仅 full |
| `geometry-analyze-recesses` | 在满足闭壳与朝向条件的部件上追踪水平凹口的侧壁、底面或贯通出口。 | 仅 full |
| `geometry-survey-surface-levels` | 在局部范围内沿指定轴梳理顶点高度层和轴向面号。 | 两档，诊断 |

### 几何：按格观察、选区与度量

| 工具 ID | 一次调用能做什么 | 可见范围 |
| --- | --- | --- |
| `geometry-observe-cells` | 从局部地址读取已存格的尺寸和占据状态，可限制在指定切层。 | 两档，诊断 |
| `geometry-select-cells` | 按部件、范围、层级或状态选择格，返回可传给下一项工具的选区。 | 两档 |
| `geometry-combine-cells` | 对同一实例部件的两个格选区取并集、交集或差集。 | 两档 |
| `geometry-prioritize-cell-regions` | 从已观察到的候选格区中选出预算允许的优先调查区域。 | 两档 |
| `geometry-group-cells` | 按共用正面积格面，将选定的实格、空格或可能格划分为连通组。 | 两档 |
| `geometry-check-cell-passage` | 检查限定范围两侧之间的空格通路，区分贯通、阻断和未决。 | 两档 |
| `geometry-track-cell-layers` | 在有序切层之间追踪连通分量，列出可能的分裂与合并。 | 两档 |
| `geometry-compare-cell-material` | 估计两组选区交集与差集的体积，判断分离、接触或正体积重叠。 | 两档 |
| `geometry-measure-cell-support-contact` | 比较两个轴向支撑面的高度和覆盖面积，检查是否有面接触。 | 两档 |
| `geometry-fit-cell-datum` | 从边界格拟合局部点、轴或平面，报告残差、方向不确定度与退化情形。 | 两档 |
| `geometry-measure-cell-datum-angle` | 测量两份格拟合平面或轴的较小夹角，传播方向误差为角度区间。 | 两档 |
| `geometry-bound-cell-volume` | 优先展开最影响体积误差的区域，求选区材料体积上下界。 | 两档 |
| `geometry-measure-cells` | 按所选度量计算格体积、投影并集、占地中心、方向支撑或切片。 | 两档 |
| `geometry-locate-cell-anchor` | 求取方向极值、极值中点等锚点，报告其依据及世界位置。 | 两档 |
| `geometry-find-cell-sections` | 在指定位置范围内寻找可能达到目标截面积的格切片高度带。 | 两档 |
| `geometry-compare-cell-footprints` | 检查一组格的投影相对另一组的包含或越界，保留误差范围。 | 两档 |
| `geometry-measure-cell-footprint-distance` | 估算格选区占地到给定平面线段的距离，返回可用于阈值判断的界。 | 两档 |
| `geometry-measure-cell-opening-distance` | 用墙脚与地板支撑格识别开口，测量选定对象占地到开口的距离。 | 两档 |
| `geometry-align-cells` | 求解格选区按最小值、中心或最大值对齐所需的轴向平移区间。 | 两档 |
| `geometry-measure-cell-clearance` | 搜索两组有姿态的材料格之间的最短间隙，给出界与见证。 | 两档 |
| `geometry-read-cell-surface` | 读取某个边界叶格内裁出的表面片及其来源面号。 | 两档，诊断 |
| `geometry-refine-region` | 用已存表面证据重算局部盒内的边界格，并提交新的实例索引。 | 仅 full，诊断 |
| `geometry-extrude-cells` | 沿局部轴挤出格选区的投影，生成新的格资产。 | 两档 |
| `geometry-clip-cells` | 以局部平面裁切格选区，保留指定一侧并生成格资产。 | 两档 |

### 几何：检查源面、拆件、修形与参数编辑

| 工具 ID | 一次调用能做什么 | 可见范围 |
| --- | --- | --- |
| `analyze_geometry_components` | 按网格共用顶点索引分析一个部件内部的表面连通分量。 | 仅 full，诊断 |
| `geometry-measure-plane-angle` | 用边界格中的两块实际平面片求较小夹角和世界法向。 | 仅 full，诊断 |
| `geometry-inspect-surface-region` | 沿共边关系读取选定源面区域、边界环和相邻面。 | 仅 full，诊断 |
| `geometry-detach-surface-region` | 沿已核实的局部边界从闭壳拆出连通面区，并处理接口封合。 | 仅 full，诊断 |
| `geometry-preview-split-components` | 预览按共享边和壳嵌套关系可拆出的网格组。 | 两档 |
| `geometry-split-components` | 将导入部件中可分离的表面组拆成能独立移动的子实体。 | 两档 |
| `geometry-inspect-planar-patch` | 从种子面查找相连、同向的共面区域及其边界。 | 两档 |
| `geometry-offset-planar-patch` | 沿法向偏移相连的平面片，使相邻三角面随共享顶点变形。 | 两档 |
| `geometry-extract-part` | 将现有部件拆为原位的独立场景实体。 | 仅 full |
| `geometry-split-part` | 以部件局部平面裁分闭合网格并封口，对生成的网格执行检查。 | 两档 |
| `geometry-edit-linked-profiles` | 重建多个实例之间相互配合的棱柱轮廓，例如墙洞、窗框和窗片。 | 两档 |
| `geometry-edit-parametric-parts` | 为同一实例内的部件绑定参数，从稳定的原基准重建形状。 | 仅 full |
| `geometry-create-plate` | 生成带宽度、长度和厚度的矩形板资产。 | 两档 |
| `geometry-preview-plate-hole` | 预览原生板矩形通孔的位置和尺寸修改。 | 仅 full |
| `geometry-edit-plate-hole` | 用预览引用在指定板实例上开孔或调整已有通孔。 | 仅 full |

## 为什么人能回放，AI 也能回头查？

拿第 08 题的真实记录顺着走一次。调用 **5689** 把椅子水平移动了 `(−0.150, −0.670, 0) m`，副本从第 3 步到了第 4 步。接着，在同一个第 4 步，调用 **5732** 用格检查开门碰撞，返回“未决”；调用 **5778** 改用索引三角面检查完整角程，找到约 20.9° 的首次接触。后两次都是测量，屏幕上的椅子一直停在原处。这段过程里有两类东西要存。[三次调用所在的工程副本](../../../result/task08/children/9aa95c6ef49d528a99551ee93028932f/calls.json)

**一类是工程状态。** `.angrid` 是 SQLite 工程文件，里面存几何资产、对象、分支、步骤和检查点。点回第 3 步时，系统从已保存的状态恢复当时的场景；切到第 4 步，可以看见同一把椅子平移到了哪里。[工程存储](../../../angrid/persistence/store.py) · [历史恢复](../../../angrid/persistence/records.py)

**另一类是执行过程。** 工作区单独记录工具调用，包括目标工程、步骤、参数、状态、耗时以及结果或错误。工程 AI 另有本轮的任务、消息和进度记录。网页把这些记录按本轮运行、时间和步骤对齐，用保存的场景与可视化回执显示过程。于是同样停在第 4 步，人能在时间线上看到“查了两次碰撞”，AI 也能按调用编号读出“第一次为什么没法判断、第二次换了什么几何”。回放时不必再请模型解一次题。[执行日志](../../../angrid/transport/call_log.py) · [网页回放时间线](../../../web/src/features/history/replayTimeline.ts) · [工程文件与工作区日志](../../../docs/工程文件格式与并发编辑专题.md)

提交答复以后，验收端先从原题独立列出要求，再对照报告、工程快照和调用证据逐项检查。“移动到了指定位置”和“开门全程无碰撞”是两项不同的主张，要各自找得到依据。需要核查成品时，验收者可以点名要哪份工程、哪个步骤，由后端导出并重新读取。首轮有缺项时，求解 AI 收到具体反馈，最多自动返工一次。[交付验收入口](../../../angrid/agent/delivery_review.py) · [规划、求解与复核的交接](04-架构详图与清单/规划求解与独立复核.md)

这几层接起来之后，我才能看着画面问“它停在哪儿了”，也让 AI 能顺着同一步查到它当时拿到了哪些证据。下一节讲我怎么用这套能力反复丢题、找问题和改实现。[05 · 实现过程的问题](05-实现过程的问题.md)
