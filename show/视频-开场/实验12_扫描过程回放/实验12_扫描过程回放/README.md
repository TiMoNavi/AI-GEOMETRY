# 实验12：第三人称扫描过程回放

> **定稿入口：扫描分层工作台。** 打开 [Office 2 图层调节版](index.html?scan=office-2&skipIntro=1&t=27.5&autoplay=0)。左侧可独立开关六个图层，并切换表面格密度；底部时间轴仍能拖回逐帧采集。43 秒串联版保留作叙事演示。

> 2026-11-14：独立 iOS App「筑语扫描演示」已与原 App 并排安装。真机 Office 长扫描已通过有线复制和浏览器回放验收：1,273 组 RGB-D、5,056 个位姿、193 张照片。详见 [规划](PLAN.md) 和 [资料索引](MATERIALS.md)。

## 看什么

串联演示入口是一条可前后拖动的 **43 秒时间轴**：0–8 秒结果预告、8–13 秒 AR / 005 iPhone 片头、13–43 秒扫描与分层结果。开场直接使用本扫描的彩色 TSDF、RGB-D 点和由这些点生成的体素方块，复用第三段的同一个 Three.js 场景及 `.private/scan-replay/SCAN_ID/` 资源；不再加载原版「什么是体素」页面的另一套房间网格。拖动到任何章节会立即定位，向前拖回开场也无需重新下载房间模型。原版体素概念页本身未改动。iPhone 片头沿用原片 4–7 秒、1–3 秒的剪辑，在大摄像头特写上叠加扫描激光墙。扫描章节同步显示手机轨迹、拍摄视锥、当前 RGB 帧和按首次观测时间显现的彩色点云。六个显示层可以分别开关：彩色轻量点云、逐帧表面格网、LiDAR 终态网格、离线 TSDF 网格、RoomPlan 墙体与家具框、终态体素。默认 20 cm 格网；可切换 10 cm 或 5 cm。采集时间线压缩为 20 秒，接着四段各 1.75 秒的导出结果演示及 3 秒体素堆叠，扫描部分总长 30 秒。

扫描中，终态 TSDF 网格按照手机视锥**逐块显现**；每个可见面片要让三个顶点和中心都落在镜头内，通过深度遮挡、置信度及面法线朝向检查，才记录首次可见帧。这沿用原项目 VertexColorBaker 的可见面片判定思路，但并不声称当时已实时融合 TSDF。预览采用连贯的顶点聚类网格，避免均匀抽取孤立三角面造成碎片叠层；彩色源网格保留顶点色，单色 TSDF 源则用附近 RGB-D 观测为预览顶点着色。未被直接看见的少量面片留到扫描后的收束段。LiDAR 和 RoomPlan 可独立开关；四段后处理仅是展示节奏，**不是实际计算耗时**。柔边彩色点云是类 splat 绘制，**不是训练后的 3D Gaussian Splatting**。

2026-11-15 从已连接的 iPhone 取回约 86 秒的「Living room」应用屏幕录像。扫描章节右侧新增「iPhone 采集 / 实机录屏」播放器，原始录像与网页压缩版、封面帧保存在本机 Git 忽略的 .private/scan-replay/recordings/；旁边的「手机相机 / 竖屏同步帧」继续显示当前扫描包的 RGB-D 帧。两者来自不同房间、各自独立播放，不表示时间同步。

## 运行

在仓库根目录准备本机示例数据：

```sh
python3 Angrid-spatial-ai/experiment/实验12_扫描过程回放/prepare_replay.py
cd Angrid-spatial-ai/experiment
python3 实验12_扫描过程回放/replay_server.py --port 5189
```

主入口为 http://127.0.0.1:5189/实验12_扫描过程回放/index.html?scan=office-2&skipIntro=1&t=27.5&autoplay=0 ，打开后停在可比较扫描层的结果阶段；底部可拖回采集过程。43 秒串联演示只需去掉 skipIntro=1 与 t=27.5；串联演示加 &t=14 可定位到全片第 14 秒，&skipVoxel=1 从 iPhone 片头开始。&view=phone、&layers=points,voxels 也会进入 30 秒独立视图。单房间 ZIP 导入后直接打开独立回放。Chrome/Edge 的页面内 WebM 录制仅在独立视图提供。

开场的彩色房间表面和方块由扫描回放已加载的 TSDF 与 RGB-D 点派生；场景只创建一次。iPhone 原片仍是单独的约 50 MB 页面，在开场时预载并停在原片第 4.3 秒，避免镜头开头的黑场。进入 iPhone 段时暂停房间渲染，片头资源尚未就绪则时间轴停在 8 秒边界等待；离开后保留片头以支持往回拖。片头画面也接受总时间轴定位，回放不再由三个独立时钟串联。

对新扫描，iPhone 扫描结束后打开房间，点 **Share room**。无线可选 AirDrop 发到这台 Mac；有线可用 Finder 的文件共享，或开发者工具读取本 App 的 Documents/Houses。收到的 ZIP **不用手动解压**：

```sh
python3 Angrid-spatial-ai/experiment/实验12_扫描过程回放/prepare_replay.py \
  --source /path/to/Room.zip \
  --out Angrid-spatial-ai/experiment/.private/scan-replay/my-room
```

随后以 scan=my-room 打开页面。若另有转换后的房间 JSON，可加 --room-json /path/to/converted.json；否则新扫描使用 ARKit 会话坐标。脚本只对默认 office-2 样本自动采用它已有的房间变换。单房间 ZIP 内的原始 LiDAR PLY 会自动生成预览；TSDF 和 RoomPlan 图层仍需要相应的离线房间转换结果。这个流程是**扫描完成后的文件传输和回放**，当前没有逐帧无线直播。

本次真机数据有两个房间记录：Office（room 0）扫描约 346 秒，包含全部 RGB-D、位姿和照片；office progress（room 1）仅约 3 秒，深度与位姿均为零。Downloads 中的 office progress.zip 是 room 1 的单房间导出，只能显示其终态网格，不能重放先前的扫描。已通过有线连接从演示 App 的 Documents/Houses/2026-11-14 14.40.44/sessions/2026-11-14 14.40.45/ 复制完整会话到本地 experiment/.private/scan-replay/office-progress-session/，以 room 0 生成 scan=office-progress。AirDrop 可作为无线文件传输方案，但本次尚未实际验收到达。

本次五层展示还使用了房间 0 自己的 RoomPlan 结构和离线 TSDF。先用 bundle_to_room.py 将结构转换为房间坐标，再用本实验的 fuse_tsdf.py 以 5 cm 体素融合全部 1,273 帧，最后用 prepare_replay.py 指定 --room-json 生成浏览器资源。转换和融合产物位于本地 experiment/.private/office-progress/；连贯 TSDF 浏览器预览为 44,702 面，其中 40,744 面通过相机视锥与深度检验，在扫描章节逐步显现。单色融合源的预览使用真实 RGB-D 颜色；逐时点云仍直接来自原始 RGB-D，LiDAR 终态网格只在扫描结束后的章节出现。

在仓库的 Angrid-spatial-ai/experiment 目录可复现这次处理：

    python3 ../reference/3d-model-anything/.agents/skills/scan-to-threejs/scripts/bundle_to_room.py .private/scan-replay/office-progress-session --room 0 -o .private/office-progress/converted.json
    uv run --python 3.11 --with open3d --with numpy python -B 实验12_扫描过程回放/fuse_tsdf.py --source .private/scan-replay/office-progress-session --room-json .private/office-progress/converted.json --room-index 0 --out .private/office-progress/reference-depth/scan_room.ply
    python3 实验12_扫描过程回放/prepare_replay.py --source .private/scan-replay/office-progress-session --room-index 0 --room-json .private/office-progress/converted.json --out .private/scan-replay/office-progress --voxel-size 0.04 --pixel-stride 5

## 独立 iPhone App

工程在 [ios/](ios/)；手机图标和显示名是「筑语扫描演示」，Bundle ID 为 com.davidwilliams.roomdecorator.capture2026.replay。它保留基础扫描能力，并额外把约 15 Hz 的相机位姿及开始、暂停、恢复、结束事件写到 depth/replay.json，单房间导出时一并带走。旧 office-2 包没有这条新时间线，所以回放使用约 5 Hz 的 RGB-D 帧位姿。它尚未记录逐时 ARMeshAnchor 更新，也没有连续视频；不能据此把终态 PLY 说成实时生长网格。
