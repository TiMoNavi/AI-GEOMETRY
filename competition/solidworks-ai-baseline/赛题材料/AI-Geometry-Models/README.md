# AI + Geometry · 模型文件

[活动网站](https://hack26.ctrlpath.co/zh-CN) · [任务清单](https://hack26.ctrlpath.co/zh-CN/tasks)

本文件夹提供同一套模型的 IFC、USD、glTF（含 GLB）、OBJ、FBX 和 Blender 格式。可自行选择一种或多种，不要求兼容全部格式。

- **A · 球与正方体**：球半径 1 m，正方体边长 2.5 m。
- **B · 火箭与发射台**：火箭底部有三个形状不同、位置不对称的插脚，发射台上有对应凹槽。
- **C · 房间**：三面墙、地板、门洞和打开的门、窗户、画框，以及一张椅子。

读取后请确认单位与朝向，尺寸以米为单位。不同格式的名称、分组和坐标可能不同，以实际形状、尺寸和相对位置为准。

`.gltf` 与 `.bin`、`.obj` 与 `.mtl` 需分别保持同目录；`.glb` 可单独使用。Blender 文件需使用 5.0 或更新版本打开，仅 A、B、C 集合的实体参与任务，排除 `VIEW` 和 `C_SUPPORT` 辅助内容。

具体任务与测量规则以网站任务清单为准；**第 09 题仅使用几何信息**。

---

The same initial models are available in six formats: **A · Sphere and Cube**, **B · Rocket and Launch Pad**, **C · Room**. Choose one or more formats; supporting all formats is not required. Confirm units and orientation after import; dimensions are in metres. Keep `.gltf` with `.bin`, and `.obj` with `.mtl`. For Blender 5.0+, use physical objects in A, B and C only, excluding `VIEW` and `C_SUPPORT`. See the [task list](https://hack26.ctrlpath.co/en/tasks) for requirements; **Task 09 uses geometry only**.
