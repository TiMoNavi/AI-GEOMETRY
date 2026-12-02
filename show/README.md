# 原理视频工作台

观看成片可直接打开[五部分完整合辑（含 BGM）](五部分-完整合辑-含BGM.mp4) 或[仓库链接版](五部分-完整合辑-仓库链接.mp4)。分段视频保存在各自的制作目录，技术交流讲义按背景、构想、实现、AI 工作流程、结果验证和演示制作编排。[六部分讲义目录](技术交流/六部分总目录.md)

在这个目录里启动 AI 编程助手。现成的 octree 样片用 Three.js 创建三维立方体，用 Anatomy 的投影工具绘制等轴参考图，用 HyperFrames 将模型、中文字幕和叶节点数量放在同一条时间轴上。成片位于 `renders/octree.mp4`，9 秒、1280 × 720、30 fps，静音。

## 开始使用

在 PowerShell 中运行：

```powershell
Set-Location -LiteralPath 'D:/CS_homework/creation/AI + GEOMETRY/show'
npm.cmd run preview
```

浏览器打开终端给出的地址，默认端口为 18283。拖动时间轴到第 1、4、8 秒，可分别查看一个立方体、第一次细分和第二次细分。

| 操作 | 命令 |
| --- | --- |
| 修改 JS 后重新构建 | `npm.cmd run build` |
| 检查时间轴、排版和可读性 | `npm.cmd run check` |
| 导出或更新本地 MP4 | `npm.cmd run render` |
| 查看或停止后台预览 | `npm.cmd run preview -- --status` 或 `npm.cmd run preview -- --stop` |

预览、检查、渲染在启动时都会重新构建源码。当前机器已安装依赖。其他机器需 Node.js 22 或以上、Chrome 或 Edge、PATH 中的 FFmpeg 和 FFprobe，并在此目录运行 `npm.cmd ci --registry=https://registry.npmjs.org`。可用环境变量 `HYPERFRAMES_BROWSER_PATH` 指定浏览器程序。本地样片流程无需 API 密钥。

## 让 AI 制作下一条片子

可以直接给助手这段需求：

> 参考 compositions/octree，用新目录 compositions/chair-search 做一个 12 秒横屏镜头，解释八叉树如何在房间里定位一把椅子。先用全景交代椅子位置，再高亮每一层被选中的八分区。用中文短句解释选择过程，沿用样片配色。检查、导出并抽查首中尾三帧。

每个片名对应 `compositions/<片名>/`。复制样片的 index.html、scene.js 和 assets/style.css 作为起点。同步更新 HTML 的 composition id、时间轴注册键、画布尺寸和时长。场景入口固定为 scene.js。用 `npm.cmd run preview -- chair-search` 预览新片，依次执行 `npm.cmd run check -- chair-search` 和 `npm.cmd run render -- chair-search` 后，成片在 `renders/chair-search.mp4`。多片同时预览时可追加 `--port 18284`。

| 编辑位置 | 用途 |
| --- | --- |
| compositions/octree/index.html | 片名、版式、画布、帧率和时间轴 |
| compositions/octree/scene.js | 相机、模型、逐帧状态、字幕和层级数据 |
| compositions/octree/assets/style.css | 字号、配色和元素位置 |
| .agents/skills/anatomy | 等轴技术插图、投影工具及示例 |
| .agents/skills/hyperframes 和 hyperframes-cli | 创作规范、预览、检查及渲染命令 |

样片使用 Three.js 的 SVGRenderer，适合几何分解图。需要纹理、阴影或 GLB 模型的镜头可以使用 WebGLRenderer，沿用按时间绘制的方式。预录旁白可放在该片 assets 目录，在 index.html 用带唯一 id、data-start 和 data-duration 的 audio 元素加入时间轴。

## 依赖来源

Node 依赖版本由 package-lock.json 锁定。Anatomy 取自 wheresryan22/anatomy 的 1482e8469b0a9e0d8cc18ea2740a01423d29ae80，HyperFrames 技能取自 heygen-com/hyperframes 的 8eccfd3d347acd73551b58431848cae7bb36b17f。中文字体使用 Google Fonts 的 Noto Sans SC，字体和许可证位于 fonts/。
