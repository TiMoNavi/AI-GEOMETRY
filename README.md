# 安格 AnGrid · 立方体世界模型

安格研究一个问题：把几何写进一份由立方格组成的世界状态后，能否用同一份状态测量、编辑和检查运动，再让 AI 组合这些操作去解新题？项目以三个层次检验这一设想：格子能表示什么，多个操作能否共享状态，AI 能否在未见过的任务中选择并执行这些操作。

## 从哪里开始

接手项目先看[当前状态、验收证据和下一项工作](status.md)。任务依赖与交付物见[实施任务](task.md)，研究假设、对照组和判定标准见[实验分支设计](docs/实验分支设计.md)。

| 目的 | 入口 |
| --- | --- |
| 理解世界里存什么，物体跨格移动时如何保持身份 | [方块、物体与状态](docs/安格世界模型核心设计.md) |
| 了解球、自由曲面和薄壳怎样写进立方格，以及如何测距和跨格连接 | [立方体世界模型中的曲面描述](docs/立方体世界模型中的曲面描述.md) |
| 理解当前 25 cm 方块、动态显示粒度与计算精度，以及干涉查询如何递归 | [方块粒度与自适应细化专题调查](docs/方块粒度与自适应细化专题调查.md) |
| 研究 AI 从零生成物体、可编辑部件与开源像素／体素艺术工具 | [AI 物体生成与体素艺术专题调查](docs/AI物体生成与体素艺术专题调查.md) |
| 将 GLB 模型导入世界、递归八叉树字段和闭合／开放网格语义 | [GLB 几何导入与立方体递归表示专题](docs/GLB几何导入与立方体递归表示专题.md) |
| 查看匿名椅子几何数据能支持什么结构推断 | [椅子几何结构盲测](docs/椅子几何结构盲测.md) |
| 对照 AI 工具的输入输出、局部递归、计算精度与视图副作用 | [几何工具调用与原子操作专题调查](docs/几何工具调用与原子操作专题调查.md) |
| 看三个命题、精度边界和对照实验 | [立方体世界模型研究方案](docs/安格立方体世界模型研究方案.md) |
| 了解模型如何运行，以及怎样分阶段搭建 | [运行与搭建](docs/运行与搭建.md) |
| 规划网页中的 AI 对话、操作历史和逐步回放 | [AI 立方体工作台交互设计](docs/AI立方体工作台交互设计.md) |
| 生成方块、移动顶层并离线恢复任一步 | [世界格式与命令行](docs/M1世界与回放.md) · [三步执行记录](examples/m1/three_steps.json) |
| 在网页中查看历史、点选方块和播放移动过程 | [网页工作台](web/) · [三步存档](examples/m1/three_steps.json) |
| 新建、打开、另存和同时编辑不同场景 | [工程文件格式与并发编辑专题](docs/工程文件格式与并发编辑专题.md) |
| 运行第一个几何实验 | [板、孔与球的 Python 原型](prototypes/voxel_demo.py) |
| 在浏览器查看赛题和模型 | [离线预览页](competition/赛题预览.html) · [题目](competition/比赛题目.md) · [测量与提交要求](competition/比赛要求与说明.md) |
| 找到赛题与安格操作的对应关系，或下载原始输入 | [十道赛题拆解](competition/安格十道赛题拆解.md) · [六种格式的附件说明](competition/AI-Geometry-Models/README.md) · [原始压缩包](competition/AI-Geometry-Models.zip) |
| 查阅论文全文、方法出处与精读 | [九篇论文的索引](reference/README.md) |

## 打开网页工作台

使用 Node.js 24 和 Python 3.9 或更高版本。从项目根目录执行以下命令，打开终端显示的本机地址。

```powershell
python -m pip install -r requirements.txt
cd web
npm ci
npm run dev
```

页面打开时呈现三步记录的终态。在历史列表点击第二步可回看移动前的 9 个选中实体。回放第三步并将进度拖到 50%，顶层方块的底面高度为 0.75 m。

想试一次分支编辑，可以先点“撤销”回到第 2 步，在“几何编辑”中把 X 位移设为 `0.25` 米，点击“移动选区”。新分支的 9 块沿世界 X 轴右移。切回 `main` 并点“重做”，可以看到原方案沿 Z 轴上移 0.5 米。撤销至初始空场景后，面板还可以生成 3×3×3 方块堆、选中顶层，再按 XYZ 三轴输入位移。

开发和生产预览都会启动本机 Python 服务。首次启动用三步演示初始化项目根目录的 `.angrid/workbench.sqlite3`。此后同一文件保存各分支、修改步骤、选区及编辑位置，关闭工作台再打开即可继续。设置 `ANGRID_DB` 可以切换文件，独立运行时也可用 `python -m angrid serve --db 路径`。同一文件由一个服务打开，网页与 AI 连接到该服务。首次安装依赖后可以离线运行。在 `web/` 执行 `npm test` 复跑回放测试，执行 `npm run build` 和 `npm run preview` 查看生产构建。[世界格式与存档生成命令](docs/M1世界与回放.md)

**工程文件**位于工具栏的“工程文件”菜单。.angrid 是保存完整场景的单体 SQLite 文件，包含该场景的物体、位置、资产、历史与分支。可新建空白工程，重新打开列表中的工程，或在新标签页并行工作。选取本机 .angrid 会导入为工作区中的独立副本，编辑保存到该副本；用“下载当前工程文件”导出最新版本。一个标签页固定一份工程，GLB 导入只会把模型加入当前工程。[工程格式、API 与并发边界](docs/工程文件格式与并发编辑专题.md)

### 导入 GLB 场景

网页“几何编辑”面板可以从项目工作树导入 GLB 并加入场景。默认样例路径为 `competition/AI-Geometry-Models/GLTF/AI_Geometry_Input.glb`，部件 ID `A002` 是已知尺寸立方体，体素边长默认为 0.2 m。清空部件 ID 可选择整份 GLB。导入先保存不可变几何资产，再创建历史记录中的场景实体。场景显示精度滑块只控制网页画面，不改变导入体素格宽或查询参数。闭合网格会生成体素实心与边界格，开放网格仅记录观测表面，其余仍为未知。

外部 AI 通过同一工具目录调用 `import_model` 和 `instantiate_geometry_asset`。前者需要服务端可读取且位于白名单目录中的 `source_path`，后者使用前一步返回的 `asset_ref` 和当前 `world_version`。两次写入分别使用最新响应中的 `revision`、分支和独立 `call_id`。模型实体可使用现有移动、撤销重做、指定历史状态、距离查询和多视角截图接口。[统一工具契约](docs/几何工具调用与原子操作专题调查.md) · [资产与八叉树字段](docs/GLB几何导入与立方体递归表示专题.md)

## 让 AI 调用工作台工具

在支持 MCP 的客户端添加一个 stdio 服务，工作目录设为本项目根目录，命令和参数如下。将地址替换成当前工作台显示的地址。MCP 适配器使用 Python 3.10 或更高版本，首次使用时在该解释器中安装 `python -m pip install "mcp>=1.30,<2"`。

```sh
python -m angrid.mcp --url http://127.0.0.1:5173
```

连接后可以让 AI “查看上一次移动影响了哪些方块”，或“撤销刚才的上移，把同一批方块向右移一格”。MCP 和 HTTP 都从同一份[工具注册表](angrid/tools.py)发现生成、选择、平移、读历史、撤销、重做和切换分支的工具。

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

写操作传 `state.revision` 作为 `expected_revision`，生成和平移还需在 `args.base_version` 传入 `state.world_version`。MCP 客户端用 `request_branch` 指定执行分支，用工具参数 `branch` 指定 `history_switch` 的切换目标。仅运行工具服务时，可执行 `python -m angrid serve --port 8765`。用 `--record path/to/input.json` 初始化其他 v1 记录时，默认数据库为 `path/to/input.json.angrid.sqlite3`。[工具协议及错误语义](docs/几何工具调用与原子操作专题调查.md#统一调用接口)

## 用光标和 AI 指认同一个区域

在画面上方调“选区粒度”，控制下一次点选可以到达的层级。首次点选指定整个物体，再在模型上点两次，分别定位光标下较粗的局部和目标层级。想一次指认一片细格，把选区粒度调粗即可；画面仍可用细档观察。悬停轮廓预览下一次命中的范围，“返回上一级选区”放大已选区域。原生单方块支持整块选择，导入模型可沿部件八叉树下钻到已存叶格。

AI 调用 `read_region_focus` 取回该工作台当前共享的目标，核对 `matches_snapshot`，按 `world_bounds_m` 获取世界范围。目标还带有分支、步骤、实体、部件、深度和 Morton 地址。`resolve_region` 解析一个地址并列出直属子格，`set_region_focus` 让网页显示 AI 选定的区域。共享目标保存在 SQLite；平移仍操作显式选中的整个实体。局部几何写入属于后续工具。[区域工具与调用示例](docs/几何工具调用与原子操作专题调查.md#共享一个局部区域)

## 让网页和 AI 看同一步

用 `history_read` 分页找步骤，再调用 `state_read` 或 `capture_view`。两者以分支和步骤定位同一份已提交状态。步骤 0 对应初始世界，省略步骤则读取该分支当前执行位置。查看旧步期间，其他人仍可在当前步骤继续工作。下例接着使用上面的 PowerShell 函数。

```powershell
$past = Invoke-AnGridTool @{ tool = 'state_read'; args = @{ branch = 'main'; step = 2 } }
$past.result.world_version
$past.result.selection
$views = Invoke-AnGridTool @{ tool = 'capture_view'; args = @{
    branch = 'main'; step = 2; views = @('front','top','isometric'); width = 384; height = 384
} }
foreach ($img in $views.result.images) {
    [IO.File]::WriteAllBytes((Join-Path $PWD ("step-2-" + $img.view + ".png")), [Convert]::FromBase64String($img.data))
}
```

`state_read.result` 包含 `branch`、`step`、`world_version`、`world`、`selection` 和该步完整记录 `entry`。网页点历史行使用这个工具，点场景顶部“多视图”可以查看该步终态的四个标准投影。MCP 返回原生 PNG 图像内容与相机元数据，支持图像工具结果的 AI 客户端可直接看到图片。可选视角为正、后、左、右、俯、仰、等距，每边支持 64–1024 像素，默认 512。请求标准视图时无须打开浏览器。[存储结构与恢复过程](docs/安格世界模型核心设计.md#历史状态如何落盘和读取)

对同一步进行精度查询时，把该步、实体、测点与容差一起传入。计算容差不读取网页画质档，也不会改世界。

```powershell
$measurement = Invoke-AnGridTool @{
    tool = 'query_cube_clearance'
    branch = 'main'
    session_id = $past.state.session_id
    args = @{
        branch = 'main'; step = 2; entity_id = 'cube-0-0-0'
        point_m = @(0.125, 0.125, 0.125)
        query_options = @{ epsilon_m = 0.0001; max_cells = 32; source_policy = 'exact_v1_cube' }
    }
}
$measurement.result.interval_m
```

上例的 v1 方块是边长 0.25 m 的轴对齐立方体。测点位于中心时返回 [-0.125, -0.125] m，访问 1 个节点。导入模型在同一世界中保有各自的体素格宽。网页按投影大小和视锥选择显示代理，近景可展开至已保存的几何叶格。[显示粒度验收](docs/方块粒度与自适应细化专题调查.md)

要查询点到整个场景实体并集的距离，调用 `query_scene_distance`，无需提供实体 ID。它返回非负距离区间、搜索节点数和见证实体。预算在本次查询中生效；低预算时区间可能较宽，但仍覆盖真值。

```powershell
$sceneDistance = Invoke-AnGridTool @{
    tool = 'query_scene_distance'
    branch = 'main'
    session_id = $past.state.session_id
    args = @{
        branch = 'main'; step = 2
        point_m = @(0.125, 0.125, 0.875)
        query_options = @{ epsilon_m = 0.00001; max_cells = 64; source_policy = 'exact_v1_cube' }
    }
}
$sceneDistance.result.interval_m
```

场景求解会为指定世界重建 AABB 层次，并检查每个方块是否包含测点；这些预处理另行报告，不计入 `max_cells`。当前还没有按几何版本缓存层次，大场景的预处理成本需单独评估。渲染显示树的视锥裁剪只遍历视野相交区域，视图档和缩放均不会改变场景查询结果。

参数化椅子生成器可由相同工具入口调用。它将独立资产存入 SQLite，并提供稳定部件 ID、米制构造盒和紧凑占用编码。资产引用可以取回清单，但暂时不会创建 v1 世界实体。

```powershell
$state = Invoke-AnGridTool @{ tool = 'history_read'; args = @{ limit = 0 } }
$chair = Invoke-AnGridTool @{
    tool = 'generate_chair_asset'
    session_id = $state.state.session_id
    branch = $state.state.branch
    expected_revision = $state.state.revision
    tool_version = 1
    call_id = [guid]::NewGuid().ToString()
    args = @{ voxel_size_m = 0.025 }
}
$asset = Invoke-AnGridTool @{ tool = 'read_geometry_asset'; args = @{ asset_ref = $chair.result.asset_ref } }
$asset.result.parts.part_id
```

默认椅子在 25 mm 精度下有 1,216 个占用格。把 `voxel_size_m` 改为 0.0125 m 得到同一物理结构的 9,728 个占用格。资产工具写 SQLite，世界中没有椅子实体，世界版本和几何步骤不变。[参数化生成器与占用数据](angrid/generators/README.md)

## 跑一次开孔实验

从本目录执行以下命令。需要 Python 3.9 或更高版本，仅使用标准库。

```sh
python prototypes/voxel_demo.py
```

每一行都从一块实心板开始。脚本先让半径 6 mm 的解析球沿板的厚度方向扫过，再在体素板上开孔，用同一条路径复测。最后把板和路径一起平移，检查间隙区间是否保持不变。三种格距分别重新建立初始板。

读输出时看 `after interval`（开孔后的有符号径向余量范围，mm）和 `R-r`（独立解析真值）。例如孔半径 9 mm 时，真值为 +3 mm。4 mm 格距给出 [−0.35, +5.32] mm，精度未决；2 mm 格距给出 [+1.21, +4.00] mm，可以确认有净空。孔半径恰为 6 mm 时，1 mm 格距仍返回未决。每行末尾的 `pass` 表示共同平移前后区间相同。

本实验的板使用均匀立方格，球和路径由半径、两个端点给定。赛题预览页可从文件夹中双击打开，里面的模型用于查看官方输入。

## 文件放在哪里

| 目录 | 内容 |
| --- | --- |
| `docs/` | 安格的设计、研究命题和搭建计划 |
| `prototypes/` | 可直接运行的实验代码 |
| `experiments/evidence/` | 按运行日期保留的实验输出，作为状态登记的证据 |
| `competition/` | 比赛资料、十题拆解、HTML 预览和原始附件。解压目录内保留官方格式分组及配套文件 |
| `reference/` | 论文 PDF、索引和中文精读 |
