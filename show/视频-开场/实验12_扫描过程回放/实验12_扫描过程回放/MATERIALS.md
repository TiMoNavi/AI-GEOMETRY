# 实验12资料索引

以下是本机材料的对应关系。只建立引用，不复制 Pixel-UMI 的示例素材或 Cathode Studio 的成品代码到实验产物。实验私有扫描数据位于 experiment/.private，已被忽略，不进入版本库。

| 材料 | 用途 | 时间属性与注意点 |
| --- | --- | --- |
| [Pixel-UMI 查看器](../../reference/pixel_umi_point_cloud/viewer.html) 和 [方法说明](../../reference/pixel_umi_point_cloud/Pixel-UMI_点云重建方法.md) | 第三人称轨迹、FOV、视频平面和手机视角交互参考 | 示例是最终静态点云加移动相机；不可把其点云当作逐时重建。 |
| [Cathode Studio 视觉参考](../../reference/threeui-cathode-studio-美术风格参考/cathode-studio.html) | 等距构图、深色单场景、恒宽线条、网格淡出及扫描平面 | 参考视觉原理，不照搬录音棚模型或原代码。 |
| [实验4页面](../实验4_扫描结果的体素网格转换/index.html) 和 [图层逻辑](../shared/voxel-page.js) | 深度点、TSDF/PLY 网格、表面体素、RoomPlan 家具和边界的现有展示定义 | 页面显示的是终态证据；格子没有原始采集时间。实验4保持独立。 |
| [实验4深度投影脚本](../实验4_扫描结果的体素网格转换/prepare_voxel_evidence.py) | 深度、置信度、位姿和 worldToRoom 的投影约定 | 每四像素取样；只表达观测表面，不推断自由空间。 |
| [原 iPhone App 数据格式](../../../reference/3d-model-anything/apps/house-capture/README.md) | RGB-D、PLY、RoomPlan、相机内参和导出契约 | 深度彩色帧最多约 5 Hz；已有终态 PLY，缺逐时网格快照和连续视频。 |
| [实验12独立 iOS 工程](ios/) |「筑语扫描演示」位姿与事件记录版 | 源码从原 App 复制，独立 Bundle ID、图标和签名产物；已并排安装并启动，仍待新扫描真机验收。 |
| [office-2 转换结果](../.private/office-2/converted.json) | 房间 polygon、6 段墙、5 个家具对象及 worldToRoom | 房间局部坐标；仅本机私有数据。 |
| [office-2 原始 RGB-D 记录](../../../reference/3d-model-anything/data/captures-in/iphone-second-scan-raw/) | 274 帧、约 58.5 秒的时间线验证 | 旧 App 采样；不要把新草稿的 15 Hz 位姿当成它已有的数据。 |
| [office-2 终态 LiDAR PLY](../.private/office-2/mesh-voxels/raw-room.ply) | 房间局部的终态网格预览来源 | 无每个三角面的首次观测时间；网页使用房间内抽稀副本。 |
| [office-2 TSDF 融合网格](../.private/office-2/reference-depth/scan_room.ply) | 离线融合的终态彩色表面 | 演示中按真实深度视锥揭示其可见面片；标签明确说明它不是逐帧实时融合。 |
| [实验4网格/体素缓存](../.private/office-2/mesh-surface-grids.json) 和 [全帧深度点格](../.private/office-2/full-depth-surface-025.ply) | 终态图层对齐与密度对比 | 与扫描时间线分开；若要渐进显示，须由逐帧数据重新赋予首次观测时间。 |
| [后续分层清单](../.private/office-2/derived-v1/layer-manifest.json) | 已测家具表面、推断结构、冲突和未知区域的来源标记 | 不属于实验4的原始输入；可作为后处理章节的可选资料，保留 measured/inferred 区别。 |

用户随后授权继续实验12。当前网页和本机 office-2 回放数据已更新，iOS 独立演示 App 已签名并排安装并启动；尚无新 App 的完成扫描。生成物、截图和扫描数据均位于 experiment/.private/，不会进入版本库。

本地构建注意：此前的无签名编译覆盖了原参考工程 build/Build/Products/Release-iphoneos/HouseCapture.app，该本地 Release 产物现在未签名，不能直接用于重装。手机里原已安装的 App 没有被替换；原参考源码的四处既有本地修复保留。以后如需重装原版，必须重新做签名构建。
