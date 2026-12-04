# 安格项目当前状态

本页是项目进度总入口。最近一次核对为 2026-12-05。[任务与验收定义](task.md) · [实验方案](docs/实验分支设计.md)

## 当前生产状态（2026-12-05）

| 范围 | 当前做法和已验证的边界 |
| --- | --- |
| 拆题 | 小型只读任务、完整单对象快照可一次生成六字段清单。多对象、复杂交付和历史十题使用三段规划，并支持断点恢复。[实现](angrid/agent/planner.py) |
| 工具与证据 | MCP 入口为搜索、描述、执行。默认体素模式有 68 个普通后端操作，加诊断共 73 个；完整模式分别为 86 和 97 个。单资产和批量放置在普通搜索中合并推荐。计划明确选定方法时，可向执行器传入当前模式的只读模板；多义表达交回执行器搜索。[目录](angrid/protocol/tool_discovery.py) · [十题历史调用兼容性](experiments/recursive_space_ab/storage/solver_catalog_trial.json) |
| 已验证的性能 | 同一块板件的线段穿格，真实规划到求解旧版平均 9 次请求、105.93 秒，新版两次均为 3 次、平均 61.94 秒。另一道局部包围范围题答对，仍用了 6 次、56.50 秒，其中 3 次用于发现工具。两项板件实验都未运行独立验收。[穿格实测](experiments/recursive_space_ab/storage/planner_solver_e2e_trial.json) · [包围范围实测](experiments/recursive_space_ab/storage/solver_local_bounds_trial.json) |
| 重点题复测 | 05 独立几何复核通过，但正式自动验收两轮后仍因形状/朝向快照证据未接受。07 自动验收通过且两份网格独立回读通过；本次仍发生 139 次截面调用。阶段 token、失败调用及与旧批次的比较见[统一复测记录](experiments/重点题复测_05_07/README.md)。 |

## 2026-11-27 阶段记录

| 项目 | 当前记录 |
| --- | --- |
| 项目位置 | HTTP 与 MCP 发布同一工具目录。进程内 `Session` 执行会话工具，`create_project` 和 `branch_project` 另需工程服务。网页调用其中一部分，并以页面租约协调同一工程的编辑。不同工程可由多个工作台并行编辑。[统一工具](angrid/protocol/tools.py) · [工程文件](docs/工程文件格式与并发编辑专题.md) |
| 最近验收 | 递归观察与拆件阶段的 Python 全量 226 项、前端 14 项和生产构建通过。Chromium 实测 B002 单格观察、细化、拆件及封口导出。随后用真实 stdio MCP 客户端逐字核对了几何 Skill、解题探索 Skill 和经历草案。[拆件与观察验收](web/tests/part_tools_acceptance.py) · [MCP 验收](tests/test_mcp.py) · [此前的工具核查](docs/架构与能力核查.md) |
| 本轮交付 | 网页新增工程执行日志，可查看 AI 和网页的查询、编辑、撤销、重做、失败及重试，并按任务关联多次调用。前次核查已修正异常闭壳体积误报、截面数值消去、非零格址局部边界、装配父节点边界、工具参数声明和历史分叉前游标的文件往返。历史回放、源网格读取、体素资产格式和工程文件校验已独立，原有两组 Python 导入循环已拆开。[当前架构图](docs/architecture.svg) · [反例及复查](docs/架构与能力核查.md) |
| 下一项主线 | **从单个原生特征扩展到通用形状修改与运动复查。** 原生板通孔的参数依赖图已随资产版本持久化，导入闭壳已支持平面切割和封口。多特征依赖、沿自由曲线切开部件与运动复查仍待接入。[板与孔](angrid/geometry/assets/native_geometry.py) · [网格切割](angrid/geometry/editing/mesh_partition.py) · [依赖图](angrid/geometry/assets/dependencies.py) |
| 可并行的交付 | **M3.2 历史截断撤销。** 包括按指定步骤截断、恢复被截断记录并复核分支与游标。[验收条件](task.md#m3-历史管理与持久化) |
| 阻塞 | 当前无。 |

## 主线进度

独立的十题探索 Skill 已收录首批三段 AI 解题经历，涉及第 03、04、05、10 题的子问。草案保留源面与粗格产生不同判断的反例、跨摆法复核及尚未试验的子问。MCP 可按需读取 Skill 和草案。[探索 Skill](docs/skill工具调用研究草案.md/SKILL.md) · [经历草案与复现入口](docs/skill工具调用研究草案.md/AI实现过程经历草案.md)

B001 火箭和 B002 发射台已在可回放样例中拆成两个独立实体，拆前、拆后世界边界一致。源面导出的两件分别为 1,278 和 60 个三角面。回放第 2、3、4 步，B002 同一水平切片在 20、10、5 cm 格宽下依次显现 0、2、3 处封闭空区。竖向复核见到三处上方为空、下方有材料。单切片仍可能漏掉浅槽。项目级 Skill 和 MCP 资源提供相同的选工具、取证、继续递归和停止规则。[工作台样例生成器](experiments/observation/platform_recursive_document.py) · [格证据实验](experiments/observation/octree_slice_observation.py) · [几何 Skill](.agents/skills/angrid-geometry/SKILL.md)

原生建模已从统一工具贯通到独立网格读回。两块共享资产的 125 × 125 × 15.625 mm 平板中，只给 A 开 31.25 mm 方孔，孔心测得 +15.625 mm，B 对应位置测得 −7.8125 mm。端到端用例覆盖缩孔后材料恢复、三层截面、孔壁细化、撤销重做、分支和工程重开。默认椅子精确导出可得到六个独立闭壳或一个整椅闭壳，二者体积均约 0.019 m³。按占据格导出整椅时，25 mm 与 12.5 mm 格宽分别生成 3,312 和 13,248 个三角形。[工作台操作](README.md#在工作台装配改孔和导出三角网格) · [跨模块验证](tests/test_geometry_authoring.py) · [网格读回](tests/test_mesh_export.py)

| 任务编号 | 当前进度 | 证据或交接位置 |
| --- | --- | --- |
| B00 | 已验收 | [基准实现](prototypes/voxel_demo.py) · [运行记录](experiments/evidence/B00-2026-11-26.txt) |
| M1.1 | 2026-11-26 已验收 | [空场景](examples/m1/empty.json)与[偏移方块](examples/m1/offset.json)各读写两次。全部字段一致，偏移方块的世界下角为 (0.625, −0.75, 1.75) m。 |
| M1.2 | 2026-11-26 已验收 | 生成 27 个唯一 ID、27 个格位、每层 9 个方块，父场景为空。[生成命令](docs/M1世界与回放.md) |
| M1.3 | 2026-11-26 已验收 | 按世界 Z 选中顶层 9 块，按 ID 取回相同选区。另用带局部偏移的实体核对世界高度，选区查询独立于相机。[验收用例](tests/test_m1.py) |
| M1.4 | 2026-11-26 已验收 | 顶层 9 块上移 0.5 m，其余 18 块及父版本保持原位。混入失效 ID 时整次调用失败。 |
| M1.5 | 2026-11-26 已验收 | 从[真实执行记录](examples/m1/three_steps.json)恢复第 0 至第 3 步，实体、位姿、选区逐项一致；失败步骤可恢复并保留原因。[复跑输出](experiments/evidence/M1-2026-11-26.txt) |
| M2.1 | 2026-11-26 已验收 | 网页从 M1 存档恢复 27 块，点选实体的 ID 和坐标与记录一致。[Three.js 场景](web/src/features/viewport/Scene.tsx) |
| M2.2 | 2026-11-26 已验收 | 点击历史或来源指令下的调用，另一侧同步定位，第二步高亮原位 9 块，可展开工具实参。 |
| M2.3 | 2026-11-26 已验收 | 移动进度为 0%、50%、100% 时，点选顶层块的底面高度依次为 0.5、0.75、1 m。拖动及暂停后仍保留三条调用。[回放测试](web/src/model/replay.test.ts) |
| M2.4 | 2026-11-26 已验收 | 桌面与窄屏均完成连续播放、历史中断和恢复，切换步骤保持相机矩阵与缩放。[浏览器验收](web/tests/acceptance.py) |
| M3.1 | 2026-11-26 已验收 | 从第二步右移同一组选中的 9 块，原方案仍可重做上移。分支保留父方案、派生步及前缀调用。网页回看与执行位置独立。[分支测试](tests/test_history_tools.py) |
| M3.2、M3.4 | 待开始 | 截断删除、撤回删除及完整存档工作流验收 |
| M3.3 | 工程文件交换与多分支恢复已接通，个人浏览位置待验收 | SQLite 自动保存。网页可新建具名工程、下载单个 `.angrid` 并导入为独立副本。往返用例核对两分支的世界、编辑游标、选区、共享指认和资产，同时检查损坏输入。任务要求的上次个人回看位置仍缺恢复证据。[工程往返测试](tests/test_documents.py) · [网页验收](web/tests/documents_acceptance.py) |
| M4.1 | 统一工具协议与适配器已验收 | 已登记的跨端比对覆盖 CLI 三步演示的生成、选择、平移与 HTTP/MCP 请求。CLI 提供 generate、demo、replay、serve 四个子命令。会话另有同 ID 并发重试、旧会话拒绝、原生 PNG 和按历史步测距用例。两项工程工具借助服务端的工程管理器执行。[CLI](angrid/__main__.py) · [跨端用例](tests/test_mcp.py) · [工具定义](angrid/protocol/tools.py) |
| M2.5 | 显示树与视锥裁剪已验收 | 自动／粗／标准／细档对完整、同选区、对齐方块组选择显示代理；放大时只遍历视野相交子树。代理点选解析回稳定 ID，缩放与显示精度不发写请求。桌面及窄屏的粗／细档为 20/27 个代理，近景画面一致，场景状态保持不变。[算法](web/src/geometry/visibleLod.ts) · [浏览器验收](web/tests/acceptance.py) |
| 工具演示资产 | 参数化椅子可生成并实例化 | 生成器保存六个稳定部件和 x-run 占用编码，覆盖 25 mm 与 12.5 mm 样例。把候选引用传给 `instantiate_geometry_asset` 后，会话自动转换为原生八叉树资产并建立场景实例。[生成器](angrid/generators/README.md) · [适配实现](angrid/geometry/assets/native_geometry.py) |
| M4.2、M4.3、M4.4 | 待开始 | 双轮验收用例已定义 |
| M5.1 | 独立真值集部分覆盖 | B00 有板孔与轴向解析球的余量真值，E01 有粗格小球反例。六类形状与路径的参数化样例、独立评分器及纯体素输入隔离仍待整体验收。[B00](prototypes/voxel_demo.py) · [E01](experiments/geometry/e01_occupancy.py) · [验收定义](task.md#m5-几何与多尺度表示) |
| M5.2 | 实体局部八叉树已接入 GLB 导入 | 部件树已有根格与 Morton 地址。拓扑可判时支持实心、边界和空，开放薄片保留未观测区域为未知。粗格藏球见 E01，仍需用同一版本化入口复验小球与薄片。[体素化与边界格](angrid/geometry/io/glb_voxelization.py) · [开壳与细化用例](tests/test_surface_leaves.py) |
| M5.3 | 边界格查询部分实现 | 标准工具按边界叶读取源面候选。Python 层另有精确裁剪与粗细叶公共面用例。纯占用基线、增强载荷字节数和斜面／球／跨格样例的成组对照仍待验收。[曲面片用例](tests/test_leaf_surface.py) · [候选覆盖用例](tests/test_surface_leaves.py) |
| M5.4 | 双体素实体运动待验收 | B00 只覆盖体素板与解析球沿孔轴直行。体素球与板的连续路径、半格偏置和旋转路径仍缺成组结果。[B00 基准](experiments/evidence/B00-2026-11-26.txt) |
| M5.5 | 原生板矩形通孔可修改，运动复查待验收 | 已有板资产生成、实例化、孔预览与版本化提交，可回看修改前后的世界。任务要求的穿球运动、整体移动后复查间隙及最小误判样例仍缺完整验收。[板与孔](angrid/geometry/assets/native_geometry.py) · [会话入口](angrid/application/session.py) · [任务定义](task.md#m5-几何与多尺度表示) |
| M6.1 | GLB 导入与实例化、多工作台多工程已贯通 | 源目录内静态内嵌 GLB、节点变换、米制包围盒、源字节和资产哈希均有后端验收。每个 .angrid 可携带当前场景数据和其资产历史；多个前端共用一个服务时，不同工程可并行编辑，同一工程由页面租约独占。[文件入口](angrid/importers/gltf.py) · [资产生成](angrid/geometry/io/glb_voxelization.py) · [工程格式](docs/工程文件格式与并发编辑专题.md) |
| M6.2、M6.4 | 完整案例待验收 | 导入任意受支持网格后开孔、运动检查、回放和独立复测的完整案例仍待交付。 |
| M6.3 | 历史步导出、粗细格拼接和原生试件读回已验证 | 整件并集、按部件、单个座面均可从网页下载 GLB。用独立读回器核对过孔连通、椅子尺寸与体积、粗细格共边和三角面归属。一般导入部件按已占据叶格出外壳，薄壁和任意曲面的解码误差仍待成组评估。[导出实现](angrid/geometry/io/mesh_export.py) · [独立读回用例](tests/test_mesh_export.py) · [任务定义](task.md#m6-输入导出与独立复测) |
| M7.1、M7.2、M7.3 | 待开始 | [评测命题与独立真值设计](docs/安格立方体世界模型研究方案.md) |

## 已有几何实现与调用入口

| 交付 | 集成范围与证据 |
| --- | --- |
| 装配层级 | 已注册创建装配、修改实体父级和读取直属子项的操作。装配位姿支持平移，重挂默认保留世界位置。可按装配父 ID 汇总后代的源边界和占据边界。[装配操作](angrid/geometry/editing/operations.py) · [注册表](angrid/protocol/tools.py) |
| 格内裁剪与局部细化 | `read_geometry_asset` 分页返回候选源三角面。Python 函数 `read_leaf_surface_patches` 按输入 binary64 坐标精确裁剪，返回交点、维数和法向。`refine_boundary_leaf` 与 `refine_region` 生成新的内容引用，区域细化报告子格、裁剪预算与未决地址。精确裁剪和细化可由进程内脚本调用。[裁剪](angrid/geometry/queries/leaf_surface.py) · [细化](angrid/geometry/editing/refinement.py) · [细化用例](tests/test_refinement.py) |
| 壳层拓扑 | 导入时记录连通壳层、方向和嵌套关系，按六邻接区域样本分类占据并保留嵌套空腔。开放、相交或拓扑不确定时，未判定的体积保留为 `unknown`。[实现](angrid/geometry/topology/solid_topology.py) · [用例](tests/test_solid_topology.py) |
| 参数依赖 | 原生平板的孔心、宽、深驱动四条边和孔壁，依赖图随版本保存。编辑回执记录受影响的局部范围、参数改动、八叉树记录变化与复用的面索引数量。当前每版生成完整资产，导出按所选几何重新提取网格。[依赖图](angrid/geometry/assets/dependencies.py) · [板件回归](tests/test_native_geometry.py) |
| 投影距离 | 标准读工具 `geometry-measure-projection-distance` 能测导入实体或一个部件的世界 XY 投影并集到二维线段的距离，返回区间、阈值判定和面片见证。底层通用三角形列表入口默认把来源完整性标为未确认。[注册表](angrid/protocol/tools.py) · [计算与预算](angrid/geometry/queries/projected_distance.py) · [用例](tests/test_projected_distance.py) |
| 源面面积与截面 | `geometry-measure-surface-area` 汇总一个部件的全部源三角面面积。`geometry-measure-section` 求指定平面上的轮廓，通过体积和轮廓检查后报告材料截面积，支持历史装配姿态。[面积](angrid/geometry/queries/geometry_area.py) · [截面](angrid/geometry/queries/geometry_sections.py) |

## 复跑导入验收

在仓库根目录执行 `python -m unittest tests.test_model_importer tests.test_model_history tests.test_mcp`。网页已有依赖时可执行 `npm --prefix web test` 和 `npm --prefix web run build`。浏览器脚本会修改其连接的工作库，应使用以三步演示记录初始化的独立测试库。工作台启动后执行 `python web/tests/model_import_acceptance.py --url http://127.0.0.1:4176/`，端口改为实际前端地址。[桌面用例](web/tests/model_import_acceptance.py)

## 实验证据

历史存储与多视图集成已通过 33 项 Python 测试、3 项前端测试、生产构建及桌面和窄屏 Chrome 验收。在 27 个实体的场景中连续提交 1,200 次单块平移并派生分支，磁盘库为 3,981,312 字节。移走初始 JSON 并重启后，两个分支的编辑位置和 4 幅 PNG 的 SHA-256 全部复现。2026-11-26 的动态 LOD 与查询验收另通过 56 项 Python 测试、8 项前端测试、生产构建及桌面／窄屏浏览器验收；44 步历史每页读取不超过 20 项。[长历史复现](experiments/evidence/History-SQLite-2026-11-26.txt) · [粒度与精度验收](experiments/evidence/M2.5-M5.1-2026-11-26.txt)

B00 的九组输入均为**体素板、解析球、沿孔轴直行**。九个区间覆盖真值，五组能明确判定有净空或有干涉，四组未决，九组共同平移前后区间一致。孔、球半径同为 6 mm 时，1 mm 格距仍给出 [−1.00, 0.00] mm。上述数据可作为后续对照；双体素实体、自由曲面和 AI 组合推理仍需要各自的实验。

| 实验编号 | 执行状态 | 研究结论 |
| --- | --- | --- |
| E01 | 2026-11-26 已验收 | 支持粗占用的信息上限。1 mm 与 3 mm 球向求解器提供同样的 15 字节；距球心 2 mm 的点分别在外、在内。仅复制占用至第 5 层仍未决；读取解析球重新采样后，在第 3、4 层分别确定在外、在内。[脚本](experiments/geometry/e01_occupancy.py) · [逐层输出与输入摘要](experiments/evidence/E01-2026-11-26.txt) |
| E02、E03 | 待开始 | 等预算精度与拓扑实验待实测 |
| E04、E05、E06 | 待开始 | 归属、变换累积与连续碰撞实验均待实测 |
| E07、E08、E09 | 待开始 | 分支回放、导出保真与 AI 组合泛化均待实测 |

## 怎样更新这一份状态

领取或完成子项时，在本页把它从合并行中拆出，记录任务编号、执行状态、日期、产物或阻塞原因，同步刷新顶部的“正在执行”和“下一项”。验收通过时附入口、实际结果及证据路径；复测失败时标为“需修正”并保留失败样例。实验执行状态与研究结论分别填写，结论可为“支持（附条件）”“发现反例”或“证据不足”。历史运行输出独立存放并带日期；README、任务表和专题文档仅引用本页查看进度。
