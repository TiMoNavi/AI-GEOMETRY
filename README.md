# 安格 AnGrid · 立方体世界模型

安格（AnGrid）是一个让人和 AI 一起处理三维几何问题的工作台。导入 GLB 模型，给出题面和约束，Codex 会在浏览器里可见的同一份场景上选择部件、测量尺寸或移动物体。每次编辑都会留下一个可回看的步骤，你可以点回操作前后，核对模型究竟发生了什么变化。

[十题结果与复核](result/README.md) · [实机演示](#实机演示) · [快速上手](#快速上手) · [配置 Codex 和 Jev](#配置-codex-和-jev) · [部署到自己的机器](#部署到自己的机器)

**方窗改圆 · 7 秒实机回放**　跟随工作台切换历史步骤，观察同一面墙上窗洞的变化。点击动图可打开原始录屏。

[![方窗改圆的工作台历史回放](docs/media/window-history.gif)](show/视频5-总结与回放/人机共享版/方窗改圆-点回历史实机.mp4)

## 十题结果与复核

十道题各自保留了原题、工程文件、AI 答复和操作回放。**9 题参加独立验收，其中 8 题通过，第 05 题未通过。第 06 题按要求跳过验收。** 总表按题目列出答复和逐项验收记录，第 05 题可进一步查看哪些判断仍缺少工程证据。[查看十题结果、验收结论与回放](result/README.md)

想亲自复核，可以从第 10 题「火箭与发射台对接」开始。先读答复和验收依据，再对照回放中的移动步骤。下载对接成品工程，从工作台首页选择「打开本地工程文件」，即可检查火箭和发射台的最终位置。[第 10 题答复](result/task10/answer.md) · [逐项验收记录](result/task10/verification.json) · [44 秒回放](result/task10/回放.mp4) · [对接成品工程](result/task10/children/b9bbd962663b5a4ab33d3ea50243ebb3/project.angrid)

## 实机演示

五部分完整版从立方格表示讲到实机解题和操作回放。想跳看某一段，可以按文案里的时间码定位；想复核演示中的结论，可以从技术讲解跳到对应题目的答复和验收记录。[观看五部分完整版（5 分 12 秒）](show/五部分-完整合辑-仓库链接.mp4) · [分段文案与时间码](show/五部分-完整视频文案-整合稿.md) · [AnGrid 项目技术讲解](docs/AnGrid项目技术讲解.md)

![火箭与发射台的 AnGrid 工作台实机截图，左侧是操作历史，中间是三维模型，右侧是工程 AI](docs/media/rocket-workbench.jpg)

**火箭怎样对准发射台？** 中间视口显示火箭和带孔的发射台，左侧历史列出各次操作，右侧保留工程 AI 的解题过程。选择不同历史步骤，可以复查移动前后的相对位置。遇到局部形状需要辨认时，安格可以把粗格逐层细分，检查相应位置的几何细节。

**切开球体后，切面在哪里？** 下方动图节选自工作台录屏。回放从查看球体局部的立方格，切换到翻转模型、查看平整切面的步骤。[查看完整实机视频（MP4，25 秒）](docs/media/sphere-cut.mp4)

[![球体切割回放，展示球面局部的立方格和翻转后的切面](docs/media/sphere-cut-preview.gif)](docs/media/sphere-cut.mp4)

继续观看模型表示、八叉树细分、实机解题和选区优化的演示，或打开几何 Skill 查看 Codex 如何选择工具。[前四部分视频合辑](show/前四部分-合辑.mp4) · [第五部分：人机共享与复现](show/视频5-总结与回放/第五段-人机共享与复现.mp4) · [全部视频与制作素材](show/) · [AnGrid 几何 Skill](.agents/skills/angrid-geometry/SKILL.md)

要跟随第五部分的镜头操作，可下载视频配套的回放工程，按接入说明在本机打开。片尾附有作者的联系方式。[视频配套回放](replay/README.md) · [工作台与 MCP 接入说明](docs/启动工作台与接入AI.md) · [作者微信二维码](show/视频5-总结与回放/微信二维码.png)

<details>
<summary>展开架构图，看一道题怎样从工作台进入求解、复核与回放</summary>

![AnGrid 实际架构：网页提交题面，AI 调用几何工具，工程状态和操作记录支持复核与回放](show/技术交流/02-赛题与项目构想/AnGrid实际架构.svg)

</details>

## 快速上手

当前工作台可打开 v1 工程，以及实验分支生成的 v2 砖页工程。新建体素资产、编辑几何或首次查询旧资产的八叉树索引时，工作台会按需写入 v3 布局。已升级的工程请使用支持 v3 的工作台打开。需要和旧工作台交换工程时，请保留升级前的文件副本。

十题的 25 份 v3 工程可用 `python -B experiments/recursive_space_ab/storage/full_archive_migration.py --output-dir outputs/contest-v3` 重建。工作台提供 `geometry-query-spatial`，可按部件批量查材料、选格、追踪线段或计算距离场。[迁移清单](experiments/recursive_space_ab/storage/full_archive_migration.json) · [空间查询用法与验证范围](experiments/recursive_space_ab/storage/README.md#迁移后的空间查询)

准备 Git、Python 3.12、Node.js 24（含 npm），以及**必填的 Codex 模型 API Key**。请准备好签发该 Key 的服务商提供的 Responses API 基础地址和可用模型 ID。使用 Jev 辅助选择几何区域时，另需 FoxAPI Key。

视频合集、原始录屏和较大的实验数据库使用 Git LFS 保存。要把这些文件一并下载，请先安装 [Git LFS](https://git-lfs.com/)。

```sh
git lfs install
git clone https://github.com/TiMoNavi/AI-GEOMETRY.git
cd AI-GEOMETRY
```

**Windows PowerShell**　从仓库根目录执行。这里显式指定虚拟环境中的 Python，工作台启动的后端也会使用它。

```powershell
python -m venv .venv
$env:PYTHON = (Resolve-Path .venv\Scripts\python.exe).Path
& $env:PYTHON -m pip install -r requirements.txt
npm --prefix web ci
```

**macOS / Linux**　从仓库根目录执行。

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
npm --prefix web ci
```

依赖安装完成后，继续按下一节安装 Codex CLI、填写 Key，再启动工作台并提交第一道题。

## 配置 Codex 和 Jev

| 想做什么 | 需要的凭据 | 放在哪里 |
| --- | --- | --- |
| 让工程 AI 阅读题面、调用工具解题并核验结果 | **必填**，所用模型服务商签发的 API Key。使用 OpenAI 可在 [API Keys](https://platform.openai.com/api-keys) 创建 | 仓库根目录下的 `.angrid/agent.json` → `provider.api_key` |
| 让 Jev Choice 在多个候选几何区域中选择优先检查的区域 | 有 Jev 模型权限的 [FoxAPI](https://foxapi.chat) Key | 启动 Python 后端的进程环境变量 `FOXAPI_KEY` |

### 配置 Codex Key（必填）

1. 在运行后端的机器上安装 Codex CLI，用 `codex --version` 确认终端能找到它。再给快速上手创建的 Python 环境安装 MCP 适配器，让 Codex 能调用本工作台的几何工具。

   ```sh
   npm install -g @openai/codex
   codex --version
   ```

   Windows PowerShell 使用 `& .\.venv\Scripts\python.exe -m pip install "mcp>=1.30,<2"`。macOS / Linux 使用 `.venv/bin/python -m pip install "mcp>=1.30,<2"`。

2. 在仓库根目录复制模板。已有 `.angrid/agent.json` 时直接编辑原文件。

   **Windows PowerShell**

   ```powershell
   New-Item -ItemType Directory -Force .angrid | Out-Null
   if (!(Test-Path .angrid/agent.json)) { Copy-Item agent.example.json .angrid/agent.json }
   notepad .angrid/agent.json
   ```

   **macOS / Linux**

   ```sh
   mkdir -p .angrid
   (umask 077 && cp -n agent.example.json .angrid/agent.json)
   nano .angrid/agent.json
   ```

3. 在本地文件中把 `provider.base_url`、`provider.model` 和 `provider.api_key` 改成**同一家服务商**的 API 基础地址、你有权限使用的模型 ID 和密钥。工作台会向这个地址发送密钥，并使用 Responses API。模板预填了第三方网关；使用 OpenAI 签发的 Key 时，将地址设为 `https://api.openai.com/v1`。保留模板的其余字段，以 UTF-8 保存。

4. 如果要启用 Jev，先在同一终端按下一节设置 `FOXAPI_KEY`。然后在仓库根目录启动工作台。

   ```sh
   npm --prefix web run dev
   ```

5. 打开终端显示的地址，通常是 `http://127.0.0.1:5173`。在首页填写工程名「立方体测量」和题面「创建边长 0.25 米的立方体，测量并报告它的高度」，点击「新建工程并拆题」。收到拆题清单后开始解题，在「调用记录」查看测量回执，并核对报告的高度。在终端按 Ctrl+C 可停止工作台。

### Jev：启用候选区域排序

在**启动工作台的终端**执行对应命令，按提示粘贴 FoxAPI Key。输入时不会显示密钥。若服务已运行，先按 Ctrl+C 停止，设置后在同一个终端重新启动。单独运行 Python 后端时，把变量设在后端所在的终端或服务环境中。

**Windows PowerShell**

```powershell
$env:FOXAPI_KEY = [System.Net.NetworkCredential]::new('', (Read-Host 'FoxAPI Key' -AsSecureString)).Password
```

**macOS / Linux（Bash）**

```bash
read -rsp 'FoxAPI Key: ' FOXAPI_KEY && export FOXAPI_KEY
printf '\n'
```

这个变量仅对当前终端和它启动的进程生效。Jev 通过 FoxAPI 调用 `jev-1.14.0`。在「调用记录」中查看 `geometry-prioritize-cell-regions` 的回执，`strategy_used` 为 `jev` 表示该次排序确实使用了 Jev。默认策略在候选较少时直接本地排序；缺少 Key 或远端请求失败时也能继续，并可从 `fallback_reason` 查看原因。[Jev 选区接入与回执示例](competition/Jev选区接入方案.md)

两把密钥都留在运行后端的机器上。`.angrid/` 已被 Git 忽略。仓库里的 `agent.example.json`、网页前端的 `VITE_*` 变量和 GitHub 提交中只应出现占位值。

## 部署到自己的机器

在自己的电脑或有 SSH 访问权限的服务器上，先安装上述依赖和 Codex CLI，并在**部署机器**的 `.angrid/agent.json` 中配置 Codex Key。停止开发服务，在仓库根目录执行以下命令。新开的终端需重新设置 Windows 的 `$env:PYTHON` 或激活 macOS / Linux 的虚拟环境，使用 Jev 时也需重新设置 `FOXAPI_KEY`。

```sh
npm --prefix web run build
npm --prefix web run preview -- --port 4173 --strictPort
```

保持预览进程运行，浏览器打开 `http://127.0.0.1:4173`。也可打开 `http://127.0.0.1:4173/api/documents`，看到含 `documents` 列表的 JSON 就表示网页代理已连到 Python 后端。预览服务会同时启动后端。部署时需要保留项目源码、Python 环境、前端依赖和构建出的 `web/dist/`。GitHub Pages 等纯静态托管只能提供网页文件，几何操作和 AI 会话都需要后端。

**从自己的电脑访问远程部署**　工作台默认只接受回环地址的请求。在服务器上运行上述预览命令，再在自己电脑的另一个终端执行下面的命令。把 `user@server` 换成你的 SSH 用户和主机，保持连接后在本机浏览器打开同一个 `http://127.0.0.1:4173`。

```sh
ssh -N -L 127.0.0.1:4173:127.0.0.1:4173 user@server
```

默认工作区在部署机器的 `.angrid/` 中。重启后继续使用同一目录即可恢复工程。在工作台的「工程文件」中选择「下载当前工程文件」，可把单个工程的场景和历史保存为 `.angrid` 文件。

## 从哪里开始

安格研究一个问题：把几何写进一份由立方格组成的世界状态后，能否用同一份状态测量、编辑和检查运动，再让 AI 组合这些操作去解新题？项目以三个层次检验这一设想：格子能表示什么，多个操作能否共享状态，AI 能否在未见过的任务中选择并执行这些操作。

接手项目先看[当前状态、验收证据和下一项工作](status.md)。任务依赖与交付物见[实施任务](task.md)，研究假设、对照组和判定标准见[实验分支设计](docs/实验分支设计.md)。

| 目的 | 入口 |
| --- | --- |
| 了解调用路径和模块职责，查阅 11 月 27 日核查时的工具覆盖与测量结果 | [架构图（SVG）](docs/architecture.svg) · [架构与能力核查](docs/架构与能力核查.md) |
| 理解世界里存什么，物体跨格移动时如何保持身份 | [方块、物体与状态](docs/安格世界模型核心设计.md) |
| 了解球、自由曲面和薄壳怎样写进立方格，以及如何测距和跨格连接 | [立方体世界模型中的曲面描述](docs/立方体世界模型中的曲面描述.md) |
| 理解当前 25 cm 方块、动态显示粒度与计算精度，以及干涉查询如何递归 | [方块粒度与自适应细化专题调查](docs/方块粒度与自适应细化专题调查.md) |
| 研究 AI 从零生成物体、可编辑部件与开源像素／体素艺术工具 | [AI 物体生成与体素艺术专题调查](docs/AI物体生成与体素艺术专题调查.md) |
| 将 GLB 模型导入世界、递归八叉树字段和闭合／开放网格语义 | [GLB 几何导入与立方体递归表示专题](docs/GLB几何导入与立方体递归表示专题.md) |
| 查看匿名椅子几何数据能支持什么结构推断 | [椅子几何结构盲测](docs/椅子几何结构盲测.md) |
| 对照 AI 工具的输入输出、局部递归、计算精度与视图副作用 | [几何工具调用与原子操作专题调查](docs/几何工具调用与原子操作专题调查.md) |
| 让 AI 把自然语言几何问题编排成有范围、有尺度、有停止条件的工具调用 | [AnGrid geometry Skill](.agents/skills/angrid-geometry/SKILL.md) |
| 用现有规则试做十道题，积累 AI 选择工具、改变策略和复核的实际经历 | [解题探索 Skill](docs/skill工具调用研究草案.md/SKILL.md) · [AI 实现过程经历草案](docs/skill工具调用研究草案.md/AI实现过程经历草案.md) |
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

浏览器首页列出工程和本机工程目录。首次打开「默认工作台」时，它位于三步演示记录的终态。已有工程会恢复上次的执行游标。回放演示的第三步并将进度拖到 50%，顶层方块的底面高度为 0.75 m。

**用工程 AI 解题**时，在首页填写工程名称和原始题面，可以附上 GLB、截图和测量口径。创建工程后，工作台先按文件原位放置上传的模型，再把当前分支、步骤、对象和部件范围交给拆题 AI。只给题面也能生成清单，在已有工程中则使用当前场景。清单列出待确认的基准、要实测的量和交付物。

在拆题清单中可以补充口径并重新理解。例如，明确门洞中心取墙厚中面后，按新版清单开始解题。留空补充说明可按模型当前位姿重新规划。每次修订保留原题、历次口径和清单版本，解题与独立验收使用同一版。

解题 AI 提交答复后，**验证 AI 会对照原题和限制逐项核验工程快照与工具回执**。要求交付模型时，验证 AI 指定工程、分支和步骤，由工作台导出 GLB 并重新读取文件供它核对。可以在「独立验收」查看每项要求的结论、证据和缺项，验收通过后可下载交付文件。

想试一次分支编辑，可以先点“撤销”回到第 2 步，在“几何编辑”中把 X 位移设为 `0.25` 米，点击“移动选区”。新分支的 9 块沿世界 X 轴右移。切回 `main` 并点“重做”，可以看到原方案沿 Z 轴上移 0.5 米。撤销至初始空场景后，面板还可以生成 3×3×3 方块堆、选中顶层，再按 XYZ 三轴输入位移。

**看 AI 和网页怎样执行同一项任务。** 在同一个工程打开右侧「调用记录」，窄屏点场景上方的调用记录按钮。选中一次调用可看浏览器、MCP 或 HTTP 来源、运行阶段、处理函数、耗时、输入和结果摘要、错误及前后游标。长查询运行时也会出现在列表。点击游标可回看相应快照。左侧「操作历史」按分支保存可回放步骤，撤销和重做移动该分支的执行位置。

网页一次创建模型并加入场景会记录两次关联调用。AI 可给同一任务的多次调用传相同 `trace_id`，在右栏按链路顺序展开。每次写入仍单独使用 `call_id`。原始 HTTP 客户端可发送 `X-AnGrid-Trace-Id`，通过 `GET /api/documents/{id}/calls?trace_id=…&order=asc` 分页读取。执行记录自新版服务启用起保存在本机工作区，既有历史步仍可回放。工程文件携带世界与分支历史，工作区调用日志单独存储。[执行记录实现](angrid/transport/call_log.py) · [浏览器与真实 MCP 验收](web/tests/call_trace_acceptance.py)

开发和生产预览都会启动本机 Python 服务。首次启动用三步演示初始化项目根目录的 `.angrid/geometry-workbench.sqlite3`。此后同一文件保存各分支、修改步骤、选区及编辑位置，关闭工作台再打开即可继续。设置 `ANGRID_DB` 可以切换文件，独立运行时也可用 `python -m angrid serve --db 路径`。同一文件由一个服务打开，网页与 AI 连接到该服务。首次安装依赖后可以离线运行。在 `web/` 执行 `npm test` 复跑回放测试，执行 `npm run build` 和 `npm run preview` 查看生产构建。[世界格式与存档生成命令](docs/M1世界与回放.md)

**工程文件**可以从首页选择，也可以在工作台工具栏打开。新建和导入的工程默认保存在项目根目录下的 `.angrid/geometry-workbench.sqlite3.documents/`，每份工程对应一个 `.angrid` 文件，内含物体、位置、资产、历史与分支。默认工作台保存在相邻的 `.angrid/geometry-workbench.sqlite3`。可在不同标签页打开多个工程。选取本机 `.angrid` 会导入为工作区中的独立副本，后续编辑保存到该副本。用“下载当前工程文件”可导出最新版本。GLB 导入只会把模型加入当前工程。[工程格式、API 与并发边界](docs/工程文件格式与并发编辑专题.md)

多个独立工作台前端要连接同一个后端时，先启动一次 `python -m angrid serve --port 8765`。然后在每个 `web/` 终端中设置 `$env:ANGRID_API_URL = 'http://127.0.0.1:8765'` 并运行 `npm run dev -- --port 5173`，其他前端使用不同端口。工程链接按 `/project/<工程ID>/` 区分，例如 `http://127.0.0.1:5173/project/<工程ID>/`，多个工程可以共用同一前端端口。同一工程可在多个页面查看场景、回放历史和跟踪调用。一个页面持有编辑权，可以修改场景、撤销和重做。其余页面显示「只读」，编辑页关闭后会自动争取编辑权。异常退出的编辑占用会在 30 秒内过期。不要让多个 Vite 实例各自启动后端并同时打开同一工作库。

### 导入 GLB 场景

网页“几何编辑”面板可以从项目工作树导入 GLB 并加入场景。默认样例路径为 `competition/AI-Geometry-Models/GLTF/AI_Geometry_Input.glb`，部件 ID `A002` 是已知尺寸立方体，新建工程的世界格宽与 GLB 导入格宽均默认为 0.1 m。HTTP、MCP 和 Python 调用省略 `voxel_size_m` 时也采用 0.1 m，可显式传入其他格宽。已有工程与回放按存档中的格宽读取。清空部件 ID 可选择整份 GLB。导入先保存不可变几何资产，再创建历史记录中的场景实体。场景显示精度滑块只控制网页画面，不改变导入体素格宽或查询参数。导入器在壳层拓扑和区域分类通过后才填充材料体积。开放、相交或方向异常的部件可能只获得边界格，其余体积仍为未知。`list_geometry_parts` 给出按当前证据统计的实心、仅表面及缺少证明的部件数。用 `read_geometry_asset` 回看旧资产时，原清单继续用于校验哈希，若统计不同，回执顶层另附 `effective_import_report`。[几何证据核查](docs/架构与能力核查.md)

外部 AI 通过同一工具目录调用 `import_model` 和 `instantiate_geometry_asset`。前者需要服务端可读取且位于白名单目录中的 `source_path`，后者使用前一步返回的 `asset_ref` 和当前 `world_version`。两次写入分别使用最新响应中的 `revision`、分支和独立 `call_id`。模型实体可使用现有移动、撤销重做、指定历史状态、距离查询和多视角截图接口。[统一工具契约](docs/几何工具调用与原子操作专题调查.md) · [资产与八叉树字段](docs/GLB几何导入与立方体递归表示专题.md)

## 让 AI 调用工作台工具

内置 AI 每轮从 `.angrid/agent.json` 的顶层 `tool_profile` 读取工具模式。默认 `"voxel"` 使用体素工具目录。要恢复完整目录，在同一位置设置 `"tool_profile": "full"`，下一条工程消息即生效，已有会话也会更新。[配置示例](agent.example.json)

两种模式都能调用只读工具 `geometry-prioritize-cell-regions`。默认策略 `auto` 先在本地粗查同一部件。当有结构证据的候选超过精查名额时，它把目标描述和匿名区域观察发给已配置的 FoxAPI Jev Choice；名额足够时直接返回选区。显式传 `strategy="local"` 可全程在本地排序，`strategy="jev"` 可明确要求使用 Jev。服务缺少配置或请求失败时回退到本地，回执的 `strategy_requested`、`strategy_used` 和 `fallback_reason` 记录实际路径。工作台后端优先读取 `FOXAPI_KEY`，Windows 也支持通过 pywin32 读取当前用户凭据管理器中与此工作目录绑定的凭据。[AI 选格指引](.agents/skills/angrid-geometry/references/voxel-workflows.md) · [接入与实测](competition/Jev选区接入方案.md)

在支持 MCP 的客户端添加一个 stdio 服务，工作目录设为本项目根目录，命令和参数如下。将地址替换成当前工作台显示的地址。MCP 适配器使用 Python 3.10 或更高版本，首次使用时在该解释器中安装 `python -m pip install "mcp>=1.30,<2"`。

```sh
python -m angrid.transport.mcp --url http://127.0.0.1:5173
```

stdio MCP 默认使用 `voxel`，需完整目录时在启动命令后加 `--tool-profile full`。`tools/list` 列出三个入口。`search_tools` 用中英文关键词或命令名搜索当前模式的操作，候选带有用途、副作用和八叉树标记。`describe_tool` 返回选中操作的完整参数。`call_tool` 用名称和 `arguments` 执行，返回原操作的回执。例如先搜索 `家具占地边缘到门洞的距离`，再查看 `geometry-measure-cell-footprint-distance` 的定义。执行写操作时，将会话、版本和重试字段也放在 `arguments` 中。

多个客户端可以同时连接同一工作台。所有 AnGrid MCP 客户端均使用按需发现工具目录。按拆题清单求解时，可以用中英文操作词或完整工具名搜索。“预览拆分独立部件”对应只读预览，“执行拆分独立部件”会修改调用所指向的工程，返回的 `effect` 和 `readOnlyHint` 标明操作性质。

项目 skill `$angrid-geometry` 和 MCP 资源 `angrid://skills/angrid-geometry/workflows` 按当前模式提供工作流。`voxel` 指导局部选区、材料测量和未决结果的报告，GLB 导出使用 `surface=voxel`。`full` 另提供源几何流程、研究指南 `angrid://skills/angrid-explore` 和实验记录 `angrid://skills/angrid-explore/experience`。网页与 HTTP 使用工作台的完整工具目录。[体素工作流](.agents/skills/angrid-geometry/references/voxel-workflows.md) · [编辑器操作指南](.agents/skills/angrid-geometry/SKILL.md)

连接后可以让 AI “查看上一次移动影响了哪些方块”，或“撤销刚才的上移，把同一批方块向右移一格”。MCP 和 HTTP 都从同一份[工具注册表](angrid/protocol/tools.py)发现生成、选择、平移、读历史、撤销、重做和切换分支的工具。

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

写操作传 `state.revision` 作为 `expected_revision`，生成和平移还需在 `args.base_version` 传入 `state.world_version`。工程写工具 `create_project` 和 `branch_project` 还必填 `call_id`。HTTP 工具目录在每项的 `required_envelope` 中列出所需外层字段。MCP 客户端用 `request_branch` 指定执行分支，用工具参数 `branch` 指定 `history_switch` 的切换目标。仅运行工具服务时，可执行 `python -m angrid serve --port 8765`。用 `--record path/to/input.json` 初始化其他 v1 记录时，默认数据库为 `path/to/input.json.angrid.sqlite3`。[工具协议及错误语义](docs/几何工具调用与原子操作专题调查.md#统一调用接口)

## 用光标和 AI 指认同一个区域

在画面上方调“选区粒度”，控制下一次点选可以到达的层级。首次点选指定整个物体，再在模型上点两次，分别定位光标下较粗的局部和目标层级。想一次指认一片细格，把选区粒度调粗即可；画面仍可用细档观察。悬停轮廓预览下一次命中的范围，“返回上一级选区”放大已选区域。原生单方块支持整块选择，导入模型可沿部件八叉树下钻到已存叶格。

AI 调用 `read_region_focus` 取回该工作台当前共享的目标，核对 `matches_snapshot`，按 `world_bounds_m` 获取世界范围。目标还带有分支、步骤、实体、部件、深度和 Morton 地址。`resolve_region` 解析一个地址并列出直属子格，`set_region_focus` 让网页显示 AI 选定的区域。共享目标保存在 SQLite；平移仍操作显式选中的整个实体。原生矩形板已有专用通孔预览和编辑工具，导入模型的任意局部修形仍待接入。[区域工具与调用示例](docs/几何工具调用与原子操作专题调查.md#共享一个局部区域)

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

在「多视图」中选择取景对象和部件，可以单独查看装配或某个零件。「六视图拼图」把前、左、等距、后、右、俯视图放进同一张 PNG，六格共用比例尺。AI 调用 `capture_view` 时传 `entity_id`、可选的 `part_id` 和 `layout="sheet"` 即可取得相同视图。

在「工具调用 → 建模、装配与网格导出」选择「按连通性拆件」，指定导入 GLB 的部件后点击「预览拆件」，可查看各候选的面数、封闭内腔数和局部范围。「拆为独立子件」把原实体保留为装配，子件保留原世界位姿。子件按导入时的格宽重建体素，已有的局部加密需在子件上重新执行。对于连在同一壳体上的局部特征，可按选定面区拆分。在「逐层观察立方格」中展开「局部字符切片」，可沿 X、Y、Z 任一轴查看当前格中央的截面及其图例。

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

`query_scene_distance` 计算点到场景中原生方块与模型已存占据盒并集的非负距离，返回区间、搜索节点数和见证实体。低预算时区间可能较宽。这个界限对应存储的盒子，原始 GLB 表面可以与盒边界相距一段距离。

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

### 按问题选择几何精度

检查两个实体的原始表面是否至少相距 5 mm，可以通过 HTTP 或 MCP 调用 `query_entity_relation`。把示例中的实体 ID 替换为工程里的 ID。

```json
{"entity_a_id":"chair","entity_b_id":"wall","query_options":{"source_policy":"source_surface","threshold_m":0.005,"max_cells":128,"triangle_budget":64}}
```

引擎按距离下界访问候选格对，能用包围盒作出判定时即可停止。需要表面证据时才读取候选源三角形。结果给出 `meets_threshold`、米制距离区间和可用的见证点。阈值包含等号。两层表面互相包围也可以有正的表面间距；需要判断已存体素是否重叠时，可使用默认的占据盒关系查询。`query_point_to_part` 支持在顶层实参传入同样的阈值、节点预算和面测试预算。

上述实体关系、点到部件查询在支持续查的搜索阶段用尽预算时，会返回 `continuation_ref`。可调用 `resume_geometry_query` 并传入该引用、追加的 `max_cells` 和可选的 `triangle_budget`。续查沿用原分支和步骤、候选队列及已检查的几何。每个活动工程会话在内存保留最近 8 份待续查结果，每个引用可使用一次。模型无需在消息里传回八叉树或整份面片列表。

`geometry-measure-surface-area` 返回一个部件的全部源三角面面积之和，单位 m²。`geometry-measure-section` 返回所选平面的交线，并在拓扑与截面证据充分时报告材料面积。`query_entity_bounds` 分别提供源几何与占据盒的边界，支持几何实体、部件和装配后代。对 0.25 m 格宽的 A002，源边长是 2.5 m，默认占据外壳导出后边长是 2.75 m。按用途选择测量依据。[工具核查与样例](docs/架构与能力核查.md)

### 参数化椅子

参数化椅子生成器将独立候选资产存入 SQLite，提供稳定部件 ID、米制构造盒和紧凑占用编码。将返回的 `asset_ref` 传给 `instantiate_geometry_asset` 可在指定位置放置椅子，服务会把候选转成带六个部件的八叉树资产。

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

默认椅子在 25 mm 精度下有 1,216 个占用格，12.5 mm 下有 9,728 个。单独生成资产时世界版本和几何步骤不变，随后提交实例化会创建实体和历史步骤。[参数化生成器与占用数据](angrid/generators/README.md)

### 在工作台装配、改孔和导出三角网格

在左侧「操作历史」展开 **建模、装配与网格导出**。网页从公共工具目录读取椅子、平板和孔的尺寸定义，长度以米输入。网页、HTTP 和 MCP 调用同一个执行器。

1. 选择「生成平板」，按默认尺寸分别创建 A、B。两者共用同一资产，可先将 B 沿 X 移开，便于观察。选择「编辑平板通孔」，目标选 A，孔宽填 `0.03125`，孔深留空即得到方孔。「预览通孔」显示板与孔的俯视图，点击「提交预览」才写入历史。以后仍可选 A 调整孔心或尺寸，撤销、重做或从旧步骤复测。
2. 选择「创建装配」建立父节点，再用「更改父部件」挂入 A、B。默认保留子件的世界姿态。「绕枢轴旋转」可带动整个装配。枢轴用世界坐标（米），轴可选 X、Y、Z 或输入非零方向向量，例如 `[1,2,3]`。角度按右手定则取正负，可直接输入 `35`、`20` 或 `-12.5` 度。旋转后可沿原八叉树地址复查同一块几何。
3. 选择「导出三角网格」，指定整个场景、一个实体或装配，下载当前浏览步骤的 GLB。「保留独立部件」保留各自的接触面，适合拆件。「整件并集外壳」移除接触处的内部面，适合交付整件外形。默认椅子可以导出六个有名字的闭壳，也可以导出一个整椅闭壳。在「只导出部件」选择 `seat` 可单独下载座面。

赛题 01 可将模型 C 的 14 个部件作为一个 `room` 实例导入。在其初始朝向，右、后、上分别沿世界 +X、+Y、+Z。用 `query_entity_bounds` 读地板 C001 的 `source_geometry_bounds_world_m`，取 `[minX, minY, maxZ]` 为地板上表面前左角。向 `geometry-rotate` 提交 `ids=["room"]`、该点的 `pivot_m`、`axis="z"`、`angle_deg=90` 和当前 `base_version`。从旧步骤和新步骤查询同一部件、深度、Morton 地址，即可比较同一立方格的世界边界。距离复测用 `query_entity_relation` 的 `source_policy="source_surface"`。[赛题回归用例](tests/test_pivot_rotation.py)

AI 可用 `geometry-create-plate` 和 `instantiate_geometry_asset` 建立实例，用 `geometry-preview-plate-hole` 获取 `preview_ref`，再将它与相同尺寸、目标、`base_version` 交给 `geometry-edit-plate-hole`。孔心是板局部 XY 坐标，新孔默认居中，调参时省略孔心会沿用原位置。当前特征为沿板局部 Z 贯穿的单个矩形孔。

`model-export-geometry` 接受 `branch`、`step`、`entity_ids` 及单实体的 `part_ids`。用 `mode=parts` 保留部件，`mode=assembly` 求并集。用 `surface=exact` 输出方块及原生几何的解析边界，`surface=voxel` 输出实心格和边界格的外壳、略过未知格。`auto` 对原生部件采用解析边界，对导入模型采用占据格。回执逐部件注明表面依据、资产引用和几何版本，HTTP 返回 `content_base64`，MCP 返回 GLB 资源。文件使用米和 glTF 的 Y 向上坐标。[工具定义](angrid/protocol/tools.py) · [端到端测试](tests/test_geometry_authoring.py) · [浏览器验收](web/tests/native_geometry_acceptance.py)

若要保留导入曲面及切割封口，指定 `surface=source`，多个部件选择 `mode=parts`。工作台的「逐层观察立方格」可从根格走到边界叶，查看格内源面并提交单格细化。运行 `python -m experiments.observation.platform_recursive_document` 可生成包含火箭与独立发射台的可打开工程，第 2 至 4 步记录同一台面的三种局部观察尺度。[样例生成与重开验证](experiments/observation/platform_recursive_document.py)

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
| [angrid/](angrid/) | Python 后端。包根提供 `python -m angrid` 命令行入口 |
| [angrid/core/](angrid/core/) | 世界模型、位姿、基础校验和异常 |
| [angrid/geometry/](angrid/geometry/) | `assets/` 管理几何表示，`editing/` 修改几何，`queries/` 测量几何。运动检测、空间运算、实体拓扑和网格转换分别放在 `motion/`、`spatial/`、`topology/`、`io/` |
| [angrid/importers/](angrid/importers/) · [angrid/generators/](angrid/generators/) · [angrid/visualization/](angrid/visualization/) | 将外部模型导入世界、按参数生成资产、把快照绘制成图像 |
| [angrid/application/](angrid/application/) · [angrid/persistence/](angrid/persistence/) | 前者通过 `Documents` 管理工程，`Session` 协调工具调用、事务与历史。`handlers/` 按查询、运动、区域观察和资产编辑等职责拆分处理函数。后者管理 SQLite、工程文件格式和步骤回放 |
| [angrid/protocol/](angrid/protocol/) · [angrid/transport/](angrid/transport/) | 工具声明与发现放在协议层。HTTP 服务、stdio MCP 适配器和调用日志放在传输层 |
| [angrid/agent/](angrid/agent/) | 工作台内置 AI 的配置、对话执行和存储 |
| [web/src/](web/src/) | React 与 Three.js 工作台。`app/` 组装页面，`api/` 与后端通信，`model/` 解码并回放状态，`geometry/` 处理空间计算。视口、编辑、工程、历史、工具目录和 AI 面板归入 `features/` |
| [web/tests/](web/tests/) | 浏览器工作台的端到端验收。前端单元测试与被测模块放在一起 |
| [tests/](tests/) · [examples/](examples/) | Python 测试与可直接读取的示例场景、回放记录 |
| `docs/` | 安格的设计、研究命题和搭建计划 |
| [experiments/geometry/](experiments/geometry/) | 格内精度、几何观测和建模对照实验 |
| [experiments/contest/](experiments/contest/) | 赛题几何检查、查询复核和评分器 |
| [experiments/assembly/](experiments/assembly/) | 装配接口识别与对接实验 |
| [experiments/replay/](experiments/replay/) | 赛题编辑步骤的独立回放 |
| [experiments/observation/](experiments/observation/) | 八叉树局部观测和可回放工程生成 |
| [experiments/workbench/](experiments/workbench/) | 经工作台 HTTP 或 MCP 接口运行的实验 |
| [experiments/evidence/](experiments/evidence/) | 按运行日期保留的实验输出，作为状态登记的证据 |
| [outputs/](outputs/) | 按运行或工程 ID 保存的复核产物。比赛交付的模型、生成脚本和答复放在对应赛题的结果目录 |
| [prototypes/](prototypes/) | 可直接运行的原型代码 |
| `competition/` | 比赛资料、十题拆解、HTML 预览和原始附件。解压目录内保留官方格式分组及配套文件 |
| `reference/` | 论文 PDF、索引和中文精读 |
