# 启动工作台并接入 AI

## 打开网页工作台

浏览器首页列出工程和本机工程目录。首次打开「默认工作台」时，它位于三步演示记录的终态。已有工程会恢复上次的执行游标。回放演示的第三步并将进度拖到 50%，顶层方块的底面高度为 0.75 m。

**用工程 AI 解题**时，在首页填写工程名称和原始题面，可以附上 GLB、截图和测量口径。创建工程后，工作台先按文件原位放置上传的模型，再把当前分支、步骤、对象和部件范围交给拆题 AI。只给题面也能生成清单，在已有工程中则使用当前场景。清单列出待确认的基准、要实测的量和交付物。

在拆题清单中可以补充口径并重新理解。例如，明确门洞中心取墙厚中面后，按新版清单开始解题。留空补充说明可按模型当前位姿重新规划。每次修订保留原题、历次口径和清单版本，解题与独立验收使用同一版。

解题 AI 提交答复后，**验证 AI 会对照原题和限制逐项核验工程快照与工具回执**。要求交付模型时，验证 AI 指定工程、分支和步骤，由工作台导出 GLB 并重新读取文件供它核对。可以在「独立验收」查看每项要求的结论和依据，验收通过后可下载交付文件。若缺少结果或工程证据无法支持答复，验证 AI 会列出缺项，自动退回解题 AI 返工一次。复验仍未通过时，本轮停止并保留两次验收记录。

想试一次分支编辑，可以先点“撤销”回到第 2 步，在“几何编辑”中把 X 位移设为 `0.25` 米，点击“移动选区”。新分支的 9 块沿世界 X 轴右移。切回 `main` 并点“重做”，可以看到原方案沿 Z 轴上移 0.5 米。撤销至初始空场景后，面板还可以生成 3×3×3 方块堆、选中顶层，再按 XYZ 三轴输入位移。

**看 AI 和网页怎样执行同一项任务。** 在同一个工程打开右侧「调用记录」，窄屏点场景上方的调用记录按钮。选中一次调用可看浏览器、MCP 或 HTTP 来源、运行阶段、处理函数、耗时、输入和结果摘要、错误及前后游标。长查询运行时也会出现在列表。点击游标可回看相应快照。左侧「操作历史」按分支保存可回放步骤，撤销和重做移动该分支的执行位置。

网页一次创建模型并加入场景会记录两次关联调用。AI 可给同一任务的多次调用传相同 `trace_id`，在右栏按链路顺序展开。每次写入仍单独使用 `call_id`。原始 HTTP 客户端可发送 `X-AnGrid-Trace-Id`，通过 `GET /api/documents/{id}/calls?trace_id=…&order=asc` 分页读取。执行记录自新版服务启用起保存在本机工作区，既有历史步仍可回放。工程文件携带世界与分支历史，工作区调用日志单独存储。[执行记录实现](../angrid/transport/call_log.py) · [浏览器与真实 MCP 验收](../web/tests/call_trace_acceptance.py)

开发和生产预览都会启动本机 Python 服务。首次启动用三步演示初始化项目根目录的 `.angrid/geometry-workbench.sqlite3`。此后同一文件保存各分支、修改步骤、选区及编辑位置，关闭工作台再打开即可继续。设置 `ANGRID_DB` 可以切换文件，独立运行时也可用 `python -m angrid serve --db 路径`。同一文件由一个服务打开，网页与 AI 连接到该服务。首次安装依赖后可以离线运行。在 `web/` 执行 `npm test` 复跑回放测试，执行 `npm run build` 和 `npm run preview` 查看生产构建。[世界格式与存档生成命令](M1世界与回放.md)

**工程文件**可以从首页选择，也可以在工作台工具栏打开。新建和导入的工程默认保存在项目根目录下的 `.angrid/geometry-workbench.sqlite3.documents/`，每份工程对应一个 `.angrid` 文件，内含物体、位置、资产、历史与分支。默认工作台保存在相邻的 `.angrid/geometry-workbench.sqlite3`。可在不同标签页打开多个工程。选取本机 `.angrid` 会导入为工作区中的独立副本，后续编辑保存到该副本。用“下载当前工程文件”可导出最新版本。GLB 导入只会把模型加入当前工程。[工程格式、API 与并发边界](工程文件格式与并发编辑专题.md)

多个独立工作台前端要连接同一个后端时，先启动一次 `python -m angrid serve --port 8765`。然后在每个 `web/` 终端中设置 `$env:ANGRID_API_URL = 'http://127.0.0.1:8765'` 并运行 `npm run dev -- --port 5173`，其他前端使用不同端口。工程链接按 `/project/<工程ID>/` 区分，例如 `http://127.0.0.1:5173/project/<工程ID>/`，多个工程可以共用同一前端端口。同一工程可在多个页面查看场景、回放历史和跟踪调用。一个页面持有编辑权，可以修改场景、撤销和重做。其余页面显示「只读」，编辑页关闭后会自动争取编辑权。异常退出的编辑占用会在 30 秒内过期。不要让多个 Vite 实例各自启动后端并同时打开同一工作库。

### 导入 GLB 场景

网页“几何编辑”面板可以从项目工作树导入 GLB 并加入场景。默认样例路径为 `competition/AI-Geometry-Models/GLTF/AI_Geometry_Input.glb`，部件 ID `A002` 是已知尺寸立方体，新建工程的世界格宽与 GLB 导入格宽均默认为 0.1 m。HTTP、MCP 和 Python 调用省略 `voxel_size_m` 时也采用 0.1 m，可显式传入其他格宽。已有工程与回放按存档中的格宽读取。清空部件 ID 可选择整份 GLB。导入先保存不可变几何资产，再创建历史记录中的场景实体。场景显示精度滑块只控制网页画面，不改变导入体素格宽或查询参数。导入器在壳层拓扑和区域分类通过后才填充材料体积。开放、相交或方向异常的部件可能只获得边界格，其余体积仍为未知。`list_geometry_parts` 给出按当前证据统计的实心、仅表面及缺少证明的部件数。用 `read_geometry_asset` 回看旧资产时，原清单继续用于校验哈希，若统计不同，回执顶层另附 `effective_import_report`。[几何证据核查](架构与能力核查.md)

外部 AI 通过同一工具目录调用 `import_model` 和 `instantiate_geometry_asset`。前者需要服务端可读取且位于白名单目录中的 `source_path`，后者使用前一步返回的 `asset_ref` 和当前 `world_version`。两次写入分别使用最新响应中的 `revision`、分支和独立 `call_id`。模型实体可使用现有移动、撤销重做、指定历史状态、距离查询和多视角截图接口。[统一工具契约](几何工具调用与原子操作专题调查.md) · [资产与八叉树字段](GLB几何导入与立方体递归表示专题.md)

## 让 AI 调用工作台工具

内置 AI 每轮从 `.angrid/agent.json` 的顶层 `tool_profile` 读取工具模式。默认 `"voxel"` 使用体素工具目录。要恢复完整目录，在同一位置设置 `"tool_profile": "full"`，下一条工程消息即生效，已有会话也会更新。[配置示例](../agent.example.json)

两种模式都能调用只读工具 `geometry-prioritize-cell-regions`。默认策略 `auto` 先在本地粗查同一部件。当有结构证据的候选超过精查名额时，它把目标描述和匿名区域观察发给已配置的 FoxAPI Jev Choice；名额足够时直接返回选区。显式传 `strategy="local"` 可全程在本地排序，`strategy="jev"` 可明确要求使用 Jev。服务缺少配置或请求失败时回退到本地，回执的 `strategy_requested`、`strategy_used` 和 `fallback_reason` 记录实际路径。工作台后端优先读取 `FOXAPI_KEY`，Windows 也支持通过 pywin32 读取当前用户凭据管理器中与此工作目录绑定的凭据。[AI 选格指引](../.agents/skills/angrid-geometry/references/voxel-workflows.md) · [接入与实测](../competition/Jev选区接入方案.md)

在支持 MCP 的客户端添加一个 stdio 服务，工作目录设为本项目根目录，命令和参数如下。将地址替换成当前工作台显示的地址。MCP 适配器使用 Python 3.10 或更高版本，首次使用时在该解释器中安装 `python -m pip install "mcp>=1.30,<2"`。

```sh
python -m angrid.transport.mcp --url http://127.0.0.1:5173
```

stdio MCP 默认使用 `voxel`，需完整目录时在启动命令后加 `--tool-profile full`。`tools/list` 列出三个入口。`search_tools` 用中英文关键词或命令名搜索当前模式的操作，候选带有用途、副作用和八叉树标记。`describe_tool` 返回选中操作的完整参数。`call_tool` 用名称和 `arguments` 执行，返回原操作的回执。例如先搜索 `家具占地边缘到门洞的距离`，再查看 `geometry-measure-cell-footprint-distance` 的定义。执行写操作时，将会话、版本和重试字段也放在 `arguments` 中。

多个客户端可以同时连接同一工作台。所有 AnGrid MCP 客户端均使用按需发现工具目录。按拆题清单求解时，可以用中英文操作词或完整工具名搜索。“预览拆分独立部件”对应只读预览，“执行拆分独立部件”会修改调用所指向的工程，返回的 `effect` 和 `readOnlyHint` 标明操作性质。

项目 skill `$angrid-geometry` 和 MCP 资源 `angrid://skills/angrid-geometry/workflows` 按当前模式提供工作流。`voxel` 指导局部选区、材料测量和未决结果的报告，GLB 导出使用 `surface=voxel`。`full` 另提供源几何流程、研究指南 `angrid://skills/angrid-explore` 和实验记录 `angrid://skills/angrid-explore/experience`。网页与 HTTP 使用工作台的完整工具目录。[体素工作流](../.agents/skills/angrid-geometry/references/voxel-workflows.md) · [编辑器操作指南](../.agents/skills/angrid-geometry/SKILL.md)

连接后可以让 AI “查看上一次移动影响了哪些方块”，或“撤销刚才的上移，把同一批方块向右移一格”。MCP 和 HTTP 都从同一份[工具注册表](../angrid/protocol/tools.py)发现生成、选择、平移、读历史、撤销、重做和切换分支的工具。

工作台和 MCP 的工具显示名用 `[非八叉树]` 标记完全不使用空间八叉树的工具，例如 `geometry-measure-surface-area [非八叉树]`。调用时使用目录中的 `name`。HTTP 的 `octree_usage` 和 MCP 的 `_meta.angrid.octree_usage` 可用于筛选。`none` 表示无八叉树操作，`used` 表示使用树，`conditional` 表示依输入或模式选择。截面、投影距、平面切割和网格导出还在回执中返回 `search_method`，可在执行详情查看本次实际路径。切割的路径指定位待裁三角面的方法。

程序直接接入时，通过 `GET /api/tools` 读取每个工具的参数模式、版本和副作用，通过 `POST /api/tools/call` 调用。下面的 PowerShell 示例在刚启动的演示会话中提交两次相同的撤销请求。两次返回相同的调用 ID、步骤 2 和修订号 1。

```powershell
$api = 'http://127.0.0.1:5173/api/tools/call'
function Invoke-AnGridTool($call) {
    Invoke-RestMethod -Uri $api -Method Post -ContentType 'application/json' -Body ($call | ConvertTo-Json -Depth 12)
}
$read = Invoke-AnGridTool @{ tool = 'history_read'; args = @{ limit = 0 } }
$undo = @{
    tool = 'history_undo'
    tool_version = 1
    args = @{}
    session_id = $read.state.session_id
    branch = $read.state.branch
    expected_revision = $read.state.revision
    call_id = [guid]::NewGuid().ToString()
}
1..2 | ForEach-Object {
    $reply = Invoke-AnGridTool $undo
    [pscustomobject]@{ call_id = $reply.call_id; head = $reply.state.head; revision = $reply.state.revision }
}
```

一次编辑分配一个 `call_id`。丢失响应时原样重发，服务从同一运行会话返回首次执行的结果。复用 ID 并更改内容会返回 `call_id_conflict`。其他客户端可能已经继续编辑，所以查看最新位置要另调 `history_read`。服务重启会创建新的 `session_id`，网页会刷新状态，引用旧会话的写请求会收到 `session_conflict`。

写操作传 `state.revision` 作为 `expected_revision`，生成和平移还需在 `args.base_version` 传入 `state.world_version`。工程写工具 `create_project` 和 `branch_project` 还必填 `call_id`。HTTP 工具目录在每项的 `required_envelope` 中列出所需外层字段。MCP 客户端用 `request_branch` 指定执行分支，用工具参数 `branch` 指定 `history_switch` 的切换目标。仅运行工具服务时，可执行 `python -m angrid serve --port 8765`。用 `--record path/to/input.json` 初始化其他 v1 记录时，默认数据库为 `path/to/input.json.angrid.sqlite3`。[工具协议及错误语义](几何工具调用与原子操作专题调查.md#统一调用接口)

