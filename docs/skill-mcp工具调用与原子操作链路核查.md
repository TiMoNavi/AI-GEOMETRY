# Skill、MCP、工具调用与原子操作链路核查

核查基准为 2026-11-28 工作树。文档对照 .agents/skills/angrid-geometry/SKILL.md、MCP 适配器、HTTP 服务、工具注册表、会话执行器与持久化实现。当前 TOOL_REGISTRY 有 62 个业务操作，MCP 顶层只公布 search_tools、describe_tool、call_tool 三个入口。旧版《架构与能力核查》记载的 37 项属于 11 月 27 日快照，不能代表此工作树的目录规模。

本次未连接一个用户正在运行的 AnGrid 工作台进程。计数和调用路径以此工作树源码为准，stdio MCP 到 HTTP 的集成路径由 tests/test_mcp.py 验证，该测试文件 10 项全部通过。

## 总体架构

```mermaid
flowchart LR
    U[用户任务] --> A[AI 读取 Skill 与任务约束]
    R[angrid://skills/angrid-geometry] -. read_resource 读取本地原文 .-> A

    A --> S[search_tools]
    S -->|GET /api/tools，按意图检索| C[当前 62 项 TOOL_REGISTRY]
    S --> D[候选操作摘要]
    D --> T[describe_tool]
    T -->|GET /api/tools，生成 MCP Tool Schema| X[操作参数契约]
    X --> K[call_tool name + arguments]

    K -->|拆分 envelope、业务 args、trace header| M[MCP HTTP adapter]
    M -->|POST /api/tools/call| H[server ToolHandler]
    H --> I[Session.invoke]
    I --> V[校验 session、branch、revision、version、call_id]
    V --> G{scope / effect 分派}

    G -->|world_write 或选区记录| W[_geometry_call → handler → step / diff]
    W --> WS[BranchStore / SQLite 原子写入]
    G -->|read| Q[只读 handler，绑定分支与快照]
    G -->|session_write / asset_write| P[会话元数据或不可变资产写入]
    G -->|workspace document_write| D2[Documents.workspace_tool]

    WS --> O[统一响应与 state]
    Q --> O
    P --> O
    D2 --> O
    O -->|普通结果| J[JSON structuredContent]
    O -->|capture_view| IMG[MCP ImageContent + metadata]
    O -->|GLB 导出| GLB[EmbeddedResource + metadata]
```

图中 Skill URI 是 MCP resource，不是第四个工具。MCP list_tools() 的结果固定为三个入口，运行时业务操作列表按需从 HTTP 目录读取。调用成功后，图片和 GLB 有专用 MCP 内容块，普通结果为 JSON 结构化内容。

## 调用链逐段核查

| 阶段         | 当前实现                                                                                                                                                                                     | 形成的最小结果                                     |
| ------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------- |
| Skill 加载   | angrid/transport/mcp.py 的 read_resource() 读取 .agents/skills/angrid-geometry/SKILL.md，并注册 angrid://skills/angrid-geometry 和工作流资源                                                           | 一份指导模型如何分解任务、选择证据和调用工具的原文 |
| 搜索操作     | search_tools 每次读取 GET /api/tools，对名称、标题、说明、参数名和工具组做词项匹配与排序，默认至多返回 6 个候选                                                                              | 候选摘要列表，不执行几何运算                       |
| 描述操作     | describe_tool 按准确名称读取当次目录定义，生成包含业务参数、操作版本、作用域、副作用注解、八叉树信息及通用 envelope 字段的 MCP Tool Schema                                                   | 一个操作的输入契约，不执行该操作                   |
| 调用操作     | call_tool 接收操作名及参数，把 trace_id 变为 HTTP header，把 request_branch、call_id、session_id、expected_revision、tool_version、source_message 等拆到请求 envelope，其余参数作为业务 args | 一次具名业务操作请求                               |
| HTTP 接入    | server.py 检查请求格式和 envelope 基础类型，按 document 找到会话，加载工程计算设置，并开始调用日志                                                                                           | 已定位工程和待执行请求                             |
| 会话执行     | Session.invoke() 检查会话、分支、修订号、工具版本、调用 ID 幂等回执和作用域，再依工具的 effect/scope 分派                                                                                    | 一份成功或失败的统一响应及状态                     |
| 业务处理     | TOOL_REGISTRY 把操作 ID 映射到 handler。普通几何写和选区记录经 _geometry_call()，只读、资产操作及工程操作走相应分支                                                                          | 一个查询结果、资产结果、工程结果，或一条历史步骤   |
| 持久化与回传 | 几何步骤、资产和回执存于工程 SQLite。MCP 适配器把图片和 GLB 转换为对应的 MCP 内容块                                                                                                          | 可供调用方读取、核验或继续组合的结果               |

### 契约与服务端校验的边界

MCP 用 describe_tool 返回的 JSON Schema 描述参数契约。HTTP 服务检查 envelope 与 JSON 请求格式，Session.invoke() 检查会话、分支、修订号、版本及幂等键，操作 handler 和几何函数继续检查具体业务参数。注册表没有为全部 62 个工具提供统一的输出 JSON Schema，实际返回字段由各操作产生。

### 当前副作用分布

| effect / scope             |         数量 | 实际边界                                                                                    |
| -------------------------- | -----------: | ------------------------------------------------------------------------------------------- |
| read / session             |           37 | 读取快照、资产、几何或导出结果。不推进几何版本                                              |
| world_write / session      |           13 | 经几何 step 处理。成功后提交实体差异并写历史                                                |
| session_write / session    |            7 | 其中选区操作 2 项会记录历史 step；保存结论、共享区域焦点和历史游标操作 5 项写会话或项目状态 |
| asset_write / session      |            3 | 写入不可变几何资产，不自动创建世界实体                                                      |
| document_write / workspace |            2 | 通过 Documents 工程服务创建工程或独立派生工程                                               |
| **合计**             | **62** | 注册表业务操作总数                                                                          |

一次世界写操作的 base_version 保护几何快照。expected_revision 保护会话写入位置。call_id 为写请求提供幂等重试。选择操作改变时间线选区但不增加 world_version。资产写入和世界实例化是不同调用，资产创建成功不代表实体已经入场。

## 当前 MCP 三个入口的原子操作

| MCP 工具      | 逻辑简述                                   | 最小原子操作                                       |
| ------------- | ------------------------------------------ | -------------------------------------------------- |
| search_tools  | 按自然语言或操作名在当前目录中找候选       | 一次只读目录检索，输出排序后的候选摘要             |
| describe_tool | 按操作 ID 返回完整输入 Schema 和执行元数据 | 一次只读契约读取，输出单个操作定义                 |
| call_tool     | 把一个已命名业务操作请求转交给对应执行器   | 调用一个注册操作，产出一个可检查结果或一次状态提交 |

## 62 个业务操作逐项

表中“最小单元”指用户或 AI 可以独立核验的单次操作结果或提交边界。对有预算的测量和路径检查，它是本次指定查询及返回的区间/证据。handler 内部遍历八叉树节点、三角面、实体对或时间区间时，这些遍历步骤仍属于同一业务调用。

### 状态、选择、历史与工程

| 工具与 effect                         | 逻辑简述                                                        | 最小原子操作                               |
| ------------------------------------- | --------------------------------------------------------------- | ------------------------------------------ |
| history_read · read                  | 读取当前状态和指定分支的调用摘要页，也可取完整步骤或分支归档    | 返回一个历史页或一个完整步骤               |
| state_read · read                    | 读取历史分支某步的世界、选区和完整调用记录                      | 返回指定快照的一份完整状态                 |
| capture_view · read                  | 对历史世界和选区生成正交 PNG 视图                               | 对一个固定快照渲染指定的一组视角           |
| resolve_region · read                | 解析实体或八叉树 Morton 地址，返回局部/世界边界、子地址及覆盖叶 | 解析一个地址并返回该地址对应的区域证据     |
| set_region_focus · session_write     | 设置或清除绑定分支、步骤的共享几何区域焦点                      | 更新一次会话焦点记录                       |
| read_region_focus · read             | 读取共享焦点，并核对它与当前位置或给定快照是否一致              | 返回一份焦点与快照匹配状态                 |
| select_top · session_write           | 选择最高世界 Z 占据高度上的全部并列实体                         | 计算最高项并提交一次选区                   |
| select_ids · session_write           | 校验 ID 后用指定实体集合替换当前选区                            | 校验并提交一个完整选区集合                 |
| history_undo · session_write         | 将活动分支游标退回到上一条可撤销的几何或选区修改                | 回退到一个历史位置                         |
| history_redo · session_write         | 恢复下一项可重做的几何或选区修改                                | 前进到一个历史位置                         |
| history_switch · session_write       | 切换到目标分支记录的编辑位置                                    | 激活一个分支及其保存游标                   |
| project-save-finding · session_write | 在当前项目快照保存结论、详情和可选调用证据引用                  | 保存或替换当前 branch/step 下的一个结论 ID |
| project-list-findings · read         | 列出项目已保存结论、快照和证据引用                              | 返回一份结论清单                           |
| create_project · document_write      | 在共享工作区创建空项目并返回 ID 与 URL                          | 创建一个独立工程文档                       |
| branch_project · document_write      | 从源工程指定分支和步骤复制历史、资产与分支                      | 创建一个独立工程副本                       |

### 几何资产、实体、装配与编辑

| 工具与 effect                                 | 逻辑简述                                               | 最小原子操作                       |
| --------------------------------------------- | ------------------------------------------------------ | ---------------------------------- |
| generate_stack · world_write                 | 在空世界按给定尺寸生成立方体堆                         | 创建并提交一个方块堆世界版本       |
| translate · world_write                      | 按世界坐标位移指定实体及其子树                         | 提交一次指定实体集合的刚体平移     |
| geometry-rotate · world_write                | 让指定实体及后代绕共享世界轴线和枢轴旋转               | 提交一次指定实体集合的刚体旋转     |
| import_model · asset_write                   | 从允许的 glTF 2.0 二进制模型导入保部件资产和占据八叉树 | 生成并保存一个不可变导入资产引用   |
| generate_chair_asset · asset_write           | 生成确定性的六部件、体素对齐椅子候选资产               | 保存一个椅子资产清单，不创建实体   |
| geometry-create-plate · asset_write          | 按尺寸和格宽生成原生矩形板资产                         | 保存一个板资产引用                 |
| instantiate_geometry_asset · world_write     | 在指定位置创建引用不可变几何资产的场景实体             | 在一个世界版本中新增一个实体引用   |
| geometry-create-assembly · world_write       | 创建有局部平移的装配节点                               | 在一个世界版本中新增一个装配节点   |
| geometry-reparent-entity · world_write       | 将实体重挂到装配或世界根，默认保持世界位置             | 修改一个实体的父级关系并提交       |
| geometry-list-children · read                | 读取装配直属子项或世界根节点                           | 返回一个快照下的直属子项列表       |
| geometry-extract-part · world_write          | 从实体拆出一个部件成为同位置、可独立移动的新实体       | 提交一次部件到实体的结构变化       |
| geometry-split-part · world_write            | 用局部平面切开闭合三角网格并封闭两侧                   | 提交一次切分及指定保留侧的几何变更 |
| geometry-edit-parametric-parts · world_write | 根据稳定源基准和绑定规则重建实例部件                   | 提交一次参数绑定或参数变更         |
| geometry-preview-plate-hole · read           | 在指定快照预览原生板的矩形贯穿孔                       | 计算一个孔参数方案并返回预览引用   |
| geometry-edit-plate-hole · world_write       | 用预览引用提交板孔新建或尺寸修改                       | 将一个已核验预览提交为几何版本     |
| geometry-refine-region · world_write         | 在实例局部盒中对边界格重新求交并更新索引               | 对一个指定区域提交一次细化索引     |
| geometry-detach-surface-region · world_write | 沿已核验边界把连通源面区域从闭合实体分离并闭合两件     | 提交一次面区分离和两件实体更新     |
| geometry-offset-planar-patch · world_write   | 沿种子三角面的法向偏移连通共面片并验证实体             | 提交一次平面片偏移                 |

### 八叉树、源表面与部件观察

| 工具与 effect                           | 逻辑简述                                                               | 最小原子操作                                  |
| --------------------------------------- | ---------------------------------------------------------------------- | --------------------------------------------- |
| read_geometry_asset · read             | 读取资产清单，或读取部件节点及其八个子节点，也可分页读取边界叶候选源面 | 读取一份资产清单或一个节点地址及其请求页      |
| geometry-observe-cells · read          | 从资产局部地址分层读取现有格，可按轴向切片限制观察范围                 | 在一个快照和切片条件下读取一组节点            |
| geometry-read-cell-surface · read      | 分页读取指定边界叶中可用的源面证据、覆盖状态和绕序                     | 读取一个叶节点的一页源面证据                  |
| geometry-inspect-surface-region · read | 沿共享边追踪选定源面，返回连通区、边界环和邻接未选面                   | 对一个面 ID 集合计算并返回连通边界证据        |
| geometry-inspect-planar-patch · read   | 找到含种子三角面的同向连通平面片，返回法向、面积、范围和邻接计数       | 检验一个种子面所在的一个平面片                |
| geometry-measure-plane-angle · read    | 测量两个边界叶平面片之间较小夹角并返回法向见证                         | 对两片平面证据计算一个角度                    |
| list_geometry_parts · read             | 分页列出稳定部件 ID、源边界、占据边界、三角面与体素数                  | 返回一页部件清单                              |
| query_entity_bounds · read             | 查询实体或部件的源几何与占据盒边界，装配会聚合后代                     | 返回一个实体或部件在局部和世界坐标下的边界    |
| analyze_geometry_components · read     | 按共享索引顶点分析源三角面连通分量，可分页返回所选分量三角形           | 返回一份连通分量报告或一个三角面页            |
| query_point_to_part · read             | 搜索点到导入或原生部件三角表面的距离，并按需判阈值或内外               | 对一个点和部件返回距离区间/阈值判定及局部证据 |
| resume_geometry_query · read           | 在原分支和原快照继续一次预算用尽的点距或实体对查询                     | 消耗一个单次 continuation 引用并追加给定预算  |

### 测量、关系、路径与导出

| 工具与 effect                                 | 逻辑简述                                                         | 最小原子操作                                           |
| --------------------------------------------- | ---------------------------------------------------------------- | ------------------------------------------------------ |
| query_cube_clearance · read                  | 测世界点到精确 v1 方块表面的有符号距离                           | 返回一个点对单个解析方块的有符号距离                   |
| query_scene_distance · read                  | 求点到场景已占据格并集的距离界                                   | 返回一个点对一个快照场景并集的距离区间                 |
| query_entity_relation · read                 | 计算两个实体或部件的占据盒间隙、表面距离或拓扑接触关系           | 对指定实体对和指定证据模式返回一份关系证据             |
| geometry-measure-projection · read           | 将指定源面或原生部件投影到世界平面，测量并集面积并可计算裁剪区域 | 对指定投影集合和一个平面返回投影并集面积               |
| geometry-survey-surface-levels · read        | 遍历区域内源顶点坐标和轴对齐面方向，返回叶节点见证               | 对一个部件和坐标轴返回有序层级证据                     |
| geometry-analyze-recesses · read             | 分析封闭外向壳上水平向上平面的内缘、墙面、底面及贯穿出口         | 对一个资产部件和指定高度返回凹槽/开口证据              |
| geometry-match-planar-landmarks · read       | 在两组无序 XY 地标间枚举满足 RMS 容差的旋转和平移匹配            | 对两个点集返回匹配、歧义和预算状态                     |
| motion-check-rotation · read                 | 检查选定源部件绕世界轴连续旋转时与静态障碍的接触和正体积重叠区间 | 检验用户指定的整段角度区间并返回确定或未决区间         |
| motion-check-translation · read              | 检查一个部件沿直线平移对另一个部件的连续接触、实体穿入和末端支撑 | 检验一次指定直线运动并返回连续路径证据                 |
| geometry-measure-volume · read               | 测源网格材料体积或以八叉树占据给出体积上下界                     | 对一个部件或实例返回一份体积测量                       |
| geometry-query-projection-containment · read | 判断一个投影是否完整位于另一投影内部，并返回越界面积和见证       | 对同一平面上的一对投影返回包含判定                     |
| geometry-derive-equal-area-profile · read    | 按简单多边形面积导出等面积圆或正方形及中心                       | 对一个平面多边形生成一个等面积解析轮廓                 |
| geometry-measure-projection-distance · read  | 测一个或多个部件在世界 XY 的投影区域或边界到二维线段的距离       | 对指定投影对象和线段返回距离区间及阈值状态             |
| geometry-measure-section · read              | 求一个部件与平面的交线，拓扑证据完整时计算截面面积               | 对一个部件和平面返回交线、轮廓及可证明面积             |
| geometry-find-section · read                 | 在给定偏移范围内搜索截面面积达到目标值的平面位置                 | 对一组面积夹逼偏移执行一次截面搜索并返回残差或未决原因 |
| geometry-measure-surface-area · read         | 对一个部件全部源三角面或原生边界求表面积                         | 返回一个部件的三角面面积和                             |
| model-export-posed-glb · read                | 对原始 GLB 场景命名根及其子树应用一次刚体变换并导出完整源场景    | 输出一个应用指定变换的 GLB 资源                        |
| model-export-geometry · read                 | 从历史快照按并集或分部件模式导出米制、Y-up GLB，可选回读网格核验 | 输出一个快照的 GLB 资源和导出元数据                    |

## 最小原子操作的语义

在这条链路中，“原子”有三个层次，不能互相替代。

| 层次       | 最小单元                                                    | 解释                                                                                                     |
| ---------- | ----------------------------------------------------------- | -------------------------------------------------------------------------------------------------------- |
| MCP 入口层 | 一次 search、describe 或 call 请求                          | 搜索和描述只读目录。call 只指向一个业务操作                                                              |
| 业务操作层 | 一个具名注册操作的一次结果或提交                            | 测量、观察、导出形成一份可核验结果；编辑形成一次有版本约束的状态提交。较复杂的用户任务由多个操作组合     |
| 算法实现层 | 单次 handler 内的节点访问、三角面测试、实体对测试或区间细分 | 这些是计算步骤，不是单独的 MCP 调用。预算会限制其中部分遍历，结果可返回未决区间、前沿地址或 continuation |

因此，geometry-observe-cells 一次可以访问多个节点，仍是一次观察操作；motion-check-rotation 一次覆盖角度区间，内部可能递归细分时间/角度段，仍是一次连续路径检查；geometry-refine-region 可重算多个边界格，提交时作为一次世界版本更新。

## 核查结果与待注意项

- Skill 的指导与 MCP 接口相符。它要求先按问题找候选、必要时读完整参数契约、编辑前读取 history_read，并以回执版本复核。
- MCP 的 search_tools、describe_tool 和 call_tool 是协议入口。真正的几何和项目业务操作是注册表里的 62 个名称。
- 当前 registry 中一个具名写操作经统一会话执行器校验和分派。world_write 及选区记录会形成一个历史 step。资产、焦点、结论、历史游标和工程写有各自的状态边界。
- 算法内部多节点或多面遍历不是“工具调用原子”。把每个叶格拆成 MCP call 会改变现有操作粒度，也会破坏当前批量查询、预算和写事务语义。
- 文档计数存在时间快照漂移。当前注册表是 62 项，而《架构与能力核查》开头仍载有 37 项的旧计数。相关旧调查文档可用于理解概念，但应以本次核查表和 angrid/protocol/tools.py 为当前目录依据。
- 新增或改名工具时，建议同步检查 TOOL_REGISTRY、tool_definitions()、MCP 动态 schema、服务端 dispatch、幂等/历史处理和 tests/test_mcp.py。这是本次源码链路的核查清单，不是额外接口要求。

## 项目 Skill 提示词原文

以下内容从 .agents/skills/angrid-geometry/SKILL.md 按 UTF-8 读取并原样插入。

```text
---
name: angrid-geometry
description: 在 AnGrid 编辑器中观察、测量或编辑三维模型，以及比较赛题解法时使用。根据几何证据选择操作，在当前版本验证结果。
---

# 操作 AnGrid 编辑器

用户常说的是用途或目标，例如“门能打开吗”“哪几个部位能对接”。先把题面已给的约束与需要从场景发现的量分开。用形状、相邻的空实区域和相对姿态定位谁在动、谁固定、哪些表面参与，从当前快照取得部件、格或面作为依据。一个名称或包围盒能提示候选；如果两种解释都说得通，选择能把它们区分开的下一次观察。

Windows PowerShell 默认代码页可能把 UTF-8 中文读成乱码。读取仓库文本时使用 `Get-Content -Encoding UTF8`。

据此决定要验证的是位置、运动路径还是最终配合。问“会不会被挡住”时，先确定起点、运动方式和可连续到达的范围。要实际编辑时，用确认过的特征确定动作的轴、方向和顺序，编辑后按原判据复测。用户仅要求判断时，可以在当前快照模拟。观测范围或精度仍不足时，指出具体缺哪一块几何证据。

## 找到并调用操作

AnGrid MCP 只公开三个入口：`search_tools` 按目标和几何关系发现候选操作，`describe_tool` 读取一个操作的完整参数契约，`call_tool` 执行该操作。操作目录按需检索，因此每项任务先加载本 Skill 和相关工作流，再检索少量候选，不必预载整个目录。可用中文意图、几何关系或英文操作词搜索，例如 `椅子会挡住开门吗`、`窗口还是画框`、`rocket docking interface`。搜索结果用于定位候选操作，不代替对场景几何的判断。若首轮结果不贴合问题，换成可验证的关系继续搜索。

选中操作后，用 `describe_tool(name)` 检查输入、单位、读写效果和八叉树用法，再用 `call_tool(name, arguments)` 提交。已知确切操作名时可直接查看定义。一个任务可以组合多项原子操作，但每次调用都应补充或核验一个明确的几何事实。

编辑前读取 `history_read`。以当前会话和快照填写命令要求的 `session_id`、`expected_revision` 和 `base_version`，写入成功后按回执的新版本检查结果。一次编辑因连接中断需要重试时，复用原 `call_id` 和相同参数。

## 按任务查阅

- 需要选择观察区域、解释距离上下界、检查叶内表面或复核切割和旋转时，查阅[几何观察、测量与编辑工作流](references/geometry-workflows.md)。通过 MCP 读取 `angrid://skills/angrid-geometry/workflows`。
- 目标涉及可达性、无标签物体识别或装配时，同一参考页的“从用途找到几何证据”给出开门、墙面开口和接口配合的观察方法。
- 用户要求比较解法、查找反例或检验方法能否迁移时，使用[解题试验指南](../../../docs/skill工具调用研究草案/SKILL.md)。通过 MCP 读取 `angrid://skills/angrid-explore`。已完成的试验可在 [AI 实现过程经历草案](../../../docs/skill工具调用研究草案/AI实现过程经历草案.md) 或 `angrid://skills/angrid-explore/experience` 中查阅。
```

## 代码与测试定位

- MCP 适配器、resources、discovery schema 与转发逻辑见 [angrid/transport/mcp.py](../angrid/transport/mcp.py)。
- 工具描述、参数契约、副作用和 62 项注册表见 [angrid/protocol/tools.py](../angrid/protocol/tools.py)。
- HTTP 路由和请求接入见 [angrid/transport/server.py](../angrid/transport/server.py)。
- 幂等、revision 检查、业务分派和历史 step 见 [angrid/application/session.py](../angrid/application/session.py)。
- 几何编辑基本提交与世界版本更新见 [angrid/geometry/editing/operations.py](../angrid/geometry/editing/operations.py)。
- 工程级复制与创建入口见 [angrid/application/documents.py](../angrid/application/documents.py)。
- MCP 集成验收见 [tests/test_mcp.py](../tests/test_mcp.py)。本次 python -m unittest tests.test_mcp -v 共 10 项通过。
