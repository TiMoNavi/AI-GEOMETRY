# vengi 的 VoxEdit：一次体素编辑如何进入世界、历史与回放

VoxEdit 值得安格详细参考，因为它自己持有场景和体素，并允许人、脚本和外部 AI 修改它们。最值得借鉴的是一次写入之后发生的事：执行器知道改了哪个对象、哪些格子；渲染器据此更新，历史系统据此保存局部数据，其他客户端或播放器也能应用这次变化。这条路径比单独移植一种笔刷更能帮助安格做通用几何编辑。[编辑内核](vengi/src/tools/voxedit/modules/voxedit-util/SceneManager.cpp) · [体素写入](vengi/src/tools/voxedit/modules/voxedit-mcp/Authoring.cpp)

**本地版本。** 2026-11-27 收录上游 `vengi-voxel/vengi` 提交 `39bc937f0fbc7719461b5b0ee633f42d20268d34`，安格以 Git 子模块固定版本。本地检出通过 4,900 个文件的 Git 对象哈希校验。可选性能分析器 Tracy 是上游另一个子模块，本次未初始化。vengi 项目代码采用 MIT 许可，附带资源可能使用 CC BY-SA 3.0 或随资源声明的许可。[本地源码](vengi/) · [上游固定提交](https://github.com/vengi-voxel/vengi/tree/39bc937f0fbc7719461b5b0ee633f42d20268d34) · [许可](vengi/LICENSE)

在另一份包含该子模块记录的安格工作副本中，从根目录运行 `git submodule update --init -- reference/vengi` 可取回相同源码。运行 `git -C reference/vengi rev-parse HEAD` 可核对版本。

## 1. 从一个真实的编辑测试读起

打开 `ToolsTest.cpp`，搜索 `brushRequestPreservesActiveToolAndSettings`。上游测试先把用户当前工具设为画笔、形状笔刷半径设为 5，再通过 MCP 工具的执行入口向一个明确的节点 UUID 提交区域 (1,1,1) 至 (2,2,2) 和色号 1。随后它直接从模型体数据读取两个角格，核对色号；同时核对用户仍握着原来的画笔，半径仍为 5。调用场景管理器撤销后，再读第一个格，断言它恢复为空气。测试在进程内执行工具，未经过真实 MCP 网络连接。[上游测试](vengi/src/tools/voxedit/modules/voxedit-mcp/tests/ToolsTest.cpp) · [固定行号](https://github.com/vengi-voxel/vengi/blob/39bc937f0fbc7719461b5b0ee633f42d20268d34/src/tools/voxedit/modules/voxedit-mcp/tests/ToolsTest.cpp#L406-L429)

| 顺着另一条“批量放格子”路径阅读 | 设计优点与边界 |
| --- | --- |
| `PlaceVoxelsTool::execute` 接受目标、格坐标和颜色。模型局部整数坐标采用 Y 向上，也可默认当前活动对象。一批最多 50,000 个输入。 | 规则形状有形状工具，逐格例外可以批量给出。安格的 Z 向上、米制坐标、格地址和版本已有明确定义；借此 API 的形态时应显式转换。后台或回放请求宜携带当时解析出的目标。[工具实现](vengi/src/tools/voxedit/modules/voxedit-mcp/PlaceVoxelsTool.cpp) · [MCP 手册](vengi/docs/voxedit/MCP.md) |
| `paintCells` 对实际写入的格累计改动范围，并向场景管理器报告 `node.uuid()` 和这个范围。已在范围内却无需改动的格，与输入越界的格，可以区别处理。 | 一次批量编辑只需发出一次区域修改通知。返回的包围盒可能包含未改动的格，适于通知重绘或候选失效；若要精确重放，还需保存实际数据或可验证的变更。[写入循环](vengi/src/tools/voxedit/modules/voxedit-mcp/Authoring.cpp) |
| `SceneManager::modified` 按标志记录撤销、通知渲染器更新该节点区域、使选区缓存失效，并把工程标记为已修改。 | 上层工具不用各自实现历史、画面和缓存。安格还可用改动范围定位受影响的八叉树祖先、部件查询和几何依赖。上游源码也指出按节点清选区缓存有时过宽，失效范围仍值得实测。[场景更新](https://github.com/vengi-voxel/vengi/blob/39bc937f0fbc7719461b5b0ee633f42d20268d34/src/tools/voxedit/modules/voxedit-util/SceneManager.cpp#L1047-L1072) · [安格依赖图](../angrid/geometry/assets/dependencies.py) |

这里有个直接影响安格的选择。VoxEdit 对一批合法与越界坐标会写入合法项并统计跳过项；解析新颜色也可能先修改色盘。安格若把“在这块板上开孔”定义为一次版本提交，就应先验证整笔请求，再一起发布几何和依赖变化。若工具承诺尽力修改，则应逐项报告成功范围。用户点击或 AI 发来同一请求时，两种语义都要能从回执看出来。[批量工具](vengi/src/tools/voxedit/modules/voxedit-mcp/PlaceVoxelsTool.cpp) · [颜色与写入处理](vengi/src/tools/voxedit/modules/voxedit-mcp/Authoring.cpp) · [安格历史执行器](../angrid/application/session.py)

## 2. 对象可以移动、引用和重开，空间存储可以独立优化

场景节点同时有运行期整数 ID 与 UUID。父子、跨撤销的对象定位和模型引用使用 UUID。`Model` 节点拥有体数据，`ModelReference` 指向源模型；求值时通过 `resolveVolume` 取得共享体数据。子节点的世界变换由父世界矩阵和局部矩阵相乘得到。这让“移动一个实例”和“修改许多实例共用的形状”有了不同的作用对象。安格已有实体 ID、资产哈希和局部格地址；在两个实体共用一个资产时，局部编辑应指明是为其中一个实例派生新资产，还是显式更新多个引用。[节点定义](vengi/src/modules/scenegraph/SceneGraphNode.h) · [体数据解析](vengi/src/modules/scenegraph/SceneGraph.cpp) · [父子变换](vengi/src/modules/scenegraph/SceneGraphTransform.cpp) · [安格实体](../angrid/core/world.py)

VoxEdit 的 `RawVolume` 用同一套整数格读写接口覆盖两种存储。默认体素总数低于 256³ 时使用连续数组，更大区域采用按需分配的块。每个大块覆盖 256³ 格，内部以 8³ 格为一小块，随占用情况切换紧凑和稠密存储。无论内存怎样组织，一个格的空间含义保持一致。**安格可借这个接口稳定性**：区内全空、稠密实体内部、带曲面证据的八叉树边界，后端各用合适结构，上层仍按部件和局部区域查询。VoxEdit 的稀疏化节约内存；安格要回答毫米级间隙，还需自己的可变格宽、原面证据和误差语义。[体素容器说明](vengi/src/modules/voxel/RawVolume.h) · [存储选择条件](vengi/src/modules/voxel/RawVolume.cpp) · [安格局部细化](../angrid/geometry/editing/refinement.py)

## 3. 场景存档、撤销和会话回放，各自保存不同的事实

| 能力 | VoxEdit 的做法 | 安格能学到什么 |
| --- | --- | --- |
| 重开同一场景 | 当前写入的 `.vengi` 格式版本为 9。递归保存节点、UUID、引用、属性、调色板、体素和动画；读取后把文件中的模型目标编号映射回节点。旧格式从 v6 起才有可读取的节点 UUID。 | 往返测试要检查对象关系。可以用“一份几何、两个实例、一方已移动”核对重开后的身份、位姿和共享关系。[原生格式](vengi/src/modules/voxelformat/private/vengi/VENGIFormat.cpp) · [格式测试](vengi/src/modules/voxelformat/tests/VENGIFormatTest.cpp) |
| 撤销一次局部编辑 | 历史保存修改区域、裁剪后的实际数据范围和原体数据范围，局部载荷用 LZ4 压缩。内存历史容纳 64 个操作组。撤销后新写入会截断原重做路径。 | 检验“区内恢复，区外不受影响”，量一笔局部编辑实际要存多少数据。安格已有可回切的持久分支，仍可沿用此类局部载荷。[压缩与恢复](vengi/src/modules/memento/MementoHandler.cpp) · [区域恢复及历史截断测试](vengi/src/modules/memento/tests/MementoHandlerTest.cpp) · [安格分支存储](../angrid/persistence/store.py) |
| 重放一次编辑会话 | 独立的 `.vrec` 先写完整场景，再写后续编辑消息。播放器校验协议版本，把消息交给协作同步使用的处理器；接收端按 UUID 和范围应用数据，避免把收到的修改再次广播。 | 若持久回放和实时同步应用同一种已提交变更，两条路径少一套解释逻辑。安格可再断言重放后的资产内容、选区和查询见证。上游录制往返测试核对了开始播放等状态，并未逐步比较全部几何。[录制器](vengi/src/tools/voxedit/modules/voxedit-util/network/SessionRecorder.cpp) · [播放器](vengi/src/tools/voxedit/modules/voxedit-util/network/SessionPlayer.cpp) · [录制测试](vengi/src/tools/voxedit/modules/voxedit-util/tests/SessionRecorderTest.cpp) |

## 4. 给 AI 不同粒度的操作，并让它能检查结果

对于“搭一把椅子”，逐格输出每条腿的全部坐标既长又容易写错。VoxEdit 允许按对象下达放置单格、画盒子或空心形状、用带图例的二维字符切片堆成立体、镜像或重着色等操作。读侧也有不同成本：先查场景摘要定位节点，再读节点体素，或看单节点和可见场景的正交／等距投影。MCP 进程以普通网络客户端接入运行中的编辑器。安格可借这种粗到细的交互，让 AI 先选物体，再改指定部件，最后以局部几何查询验收；截图适合检查位置与外观，净空还需相应的数值证据。[工具说明](vengi/docs/voxedit/MCP.md) · [场景摘要](vengi/src/tools/voxedit/modules/voxedit-mcp/GetSceneStateTool.cpp) · [截图](vengi/src/tools/voxedit/modules/voxedit-mcp/ScreenshotTool.cpp)

一次读回也值得单独检验。`GetVoxelsTool` 在稀疏坐标列表和游程编码中选较短的输出。按该提交源码推导，2×1×1 的两个模型分别是“实心色号 0、实心色号 1”和“空气、实心色号 1”，两者都会选择游程编码，并给出相同四字节 `00 01 01 01`。写入工具的上游测试则明确断言色号 0 可以是实心。这个歧义发生在 MCP 读回编码；模型内部仍保存材料状态。安格要用格子做精确查询，应把材料或占用状态与色号分别编码，加入“已知空、未知、实心色号 0”的读写往返用例。[读回编码](vengi/src/tools/voxedit/modules/voxedit-mcp/GetVoxelsTool.cpp) · [合法实心色号 0 的测试](https://github.com/vengi-voxel/vengi/blob/39bc937f0fbc7719461b5b0ee633f42d20268d34/src/tools/voxedit/modules/voxedit-mcp/tests/ToolsTest.cpp#L533-L559)

## 5. 让几何程序的中间结果成为下一步能编辑的对象

无界面的 `voxconvert` 可以按顺序在同一场景图上执行多个 `--script`。每段脚本开始前收集当时的模型节点。因此，前一段脚本创建的对象可供后一段处理。编辑器则把一次 Lua 脚本放进同一个撤销组，成功后收集各节点的变更区域。源码注明某些直接对节点变换或属性的写入仍缺撤销记录；若安格引入复合操作，需要同时核验体素、身份、位姿和属性。[命令行脚本链](vengi/src/tools/voxconvert/VoxConvert.cpp) · [编辑器脚本入口](https://github.com/vengi-voxel/vengi/blob/39bc937f0fbc7719461b5b0ee633f42d20268d34/src/tools/voxedit/modules/voxedit-util/SceneManager.cpp#L5864-L5926)

**本次实际执行了一段上游 Lua。** `splitobjects.lua` 尝试按 26 邻域把相连格搬到新模型，复制颜色并清空源格。用 Lua 5.4 运行原脚本和原遍历模块，提供最小内存节点、体数据和场景接口，取 5×2×2 的源模型。区域裁剪和性能统计在这个实验中为空操作。结果如下。[拆分脚本](vengi/src/modules/voxelgenerator/lua/scripts/splitobjects.lua) · [邻域遍历](vengi/src/modules/voxelgenerator/lua/scripts/modules/volume.lua)

| 输入 | 执行后源模型 | 执行后新模型 |
| --- | --- | --- |
| `(0,0,0)` 色号 2，`(1,1,1)` 色号 3，仅在格角接触 | 两格均为空 | 同一个新节点保存两格，颜色分别为 2、3 |
| `(4,0,0)` 色号 4，周围全空 | 该格仍为色号 4 | 没有为这枚孤立格再创建节点 |

原因可在遍历函数找到：回调在发现相邻格后触发，孤立种子自身收不到回调。由此得到安格可直接采用的验收样例：面、边、角接触分别怎样归组，孤立格是否保留，每个源格是否恰有一个去向。如果要把分量升格成实体，还应记录旧部件到新实体的对应。连通性用来定义几何分组，椅腿、靠背等语义仍需要另外的证据。此次实际运行覆盖 Lua 脚本及遍历逻辑；C++ 编辑内核、真实 MCP 网络和 GUI 的结论来自固定提交的源码及上游测试正文。

## 对安格最有价值的第一项移植

**先把一次局部形状修改贯通到状态、历史和查询。** 可选“对一个已实例化的板开方孔”作为最小实验。安格已有不可变资产、分支历史、区域定位、局部细化和参数依赖计算，接下来要连接的是编辑后产生的新资产、受影响的区域和相应的查询结果。[当前主线](../status.md) · [工具目录](../angrid/protocol/tools.py) · [依赖计算](../angrid/geometry/assets/dependencies.py)

1. **编辑前固定目标。** 两个实体引用同一块板的初始资产。记录目标实体、部件、资产哈希、局部坐标、源世界版本及方孔尺寸。预先选孔心、孔沿两侧和远离孔的一格，保存基准查询。
2. **编辑后核对实际影响。** 目标实体保留身份并引用新资产，另一个实例仍可复查原板。历史记录关联新旧资产、实际变更范围及精度依据；依赖图据此查受影响的查询或显示区域。若修改了已导入的曲面，应更新开孔处的几何证据，防止后续细化从旧源面把孔填回去。
3. **从第二个入口读回来。** 网页编辑后由 AI 按新版本查孔心，再反向测试一次。核对完整孔径和远处格，撤销后查原板，在另一分支改成不同孔宽；重开工程并分别复查两个分支。将孔沿临界点的区间与独立解析几何对照，证据不足时允许未决。

这项实验能把 VoxEdit 已经做得成熟的“对象—局部编辑—撤销—读回”，接上安格独有的研究问题：同一场景经历修改和分支之后，每次测量的几何依据及精度还能否被重现。
