# 从工程快照调用论文算法

以下持久化测量来自历史实验提交 `eb679f1`（`experiment/recursive-refinement`）。该版本在导入、编辑和索引重建时把最底两层写成 4³ SQLite 砖页，旧资产在首次索引查询时于事务内升级，数据库使用 `user_version=2`。选格、测量及源面工具仍按原地址读取，`brick_page_reads` 记录加载页数，`brick_node_lookups` 记录砖内地址访问次数。当前集成工程已继续扩展至数据库版本 3，支持砖页与平面块、边界块索引协同存储。这里保留 v2 实验数据与复现路径，不代表当前数据库格式。[历史实验读写路径与开销](persisted.md) · [当前编辑、迁移与历史回归](../../tests/test_persisted_brick_workflow.py)

本入口位于 `experiment/recursive-refinement`。从现成的 `.angrid` 工程以只读事务取一个不可变资产的部件，按需展开末端压缩块、读取带稳定面号的三角面。一次可以提交多个操作，复用同一份逻辑树、DAG、砖布局或同一分辨率的距离场。输入按部件局部坐标解释。归档中有多个同名部件时用 `--asset-ref` 指定版本。[归档接口](lab.py)

| 操作 | 输入与输出 | 适用范围 |
| --- | --- | --- |
| `dag-stats`、`select-dag` | 完整重复子树自底向上共享。选格复用分支原有 `walk_selection`，保留地址、状态、证据与预算前沿。统计含逻辑节点数、唯一节点数和数组字节。 | 签名包含有序子槽和叶面号，每个部件独立建图。数组字节只计布局缓冲区。 |
| `select-brick` | 与 DAG 选格使用相同参数，另有 `brick_size`。0 使用紧凑子槽，4 或 8 使用上树加末端浅砖。 | ESVO 和 OctNet 的布局实验，保持按原地址查回格子和源面证据的能力。 |
| `trace-segment` | 给定 `start` 和 `end`，跨过均匀叶，输出有序的材料区间、首个可能材料和首个确定实心。参数端点采用可精确解析的分数字符串。 | 根域内正长度穿越，格面采用半开约定。端点或格角的孤立接触需要闭集求交。 |
| `material-vdb` | `coordinates` 是最细层整数三维下标，原生 OpenVDB 用 tile 或 voxel 表达材料，批量返回四态。 | 需要 OpenVDB Python 绑定。索引到局部米制坐标的变换将整数下标映到格心；源面编号仍从原树读取。 |
| `signed-distance` | `points` 用局部米制坐标，外正内负，判定有符号距离是否 ≥ `threshold_m`。用八角点区间证明，跨阈值或出格时回查全部源三角面。 | 需要通过闭实体检查。立方等距网格 `resolution` 默认 6，范围 3 至 32，建场上限为 200,000 个格点与源面组合。 |
| `dual-contour` | 用变号格边的源面交点与法向解 QEF，输出近似网格、格边见证及对应源面号。 | 分辨率与有符号场共用；小于格距的缝隙可能消失，回执将拓扑标为未认证。 |
| `rank-points` | 在该部件格角样本上拟合小型模型，为 `points` 排序；`limit` 控制送入距离判定的数量。 | 预测值只用于排序；判定只覆盖实际送验的点。 |

## 运行

从本实验分支根目录运行。下面使用相邻主工作树中第 07 题的原始归档；也可直接换成其他工程路径和部件编号。

```powershell
$project = '../AI + GEOMETRY/result/task07/project.angrid'
@'
[
  {"op":"dag-stats"},
  {"op":"select-brick","brick_size":4,"max_nodes":32},
  {"op":"trace-segment","start":[0,0,0],"end":[2.5,2.5,2.5]},
  {"op":"signed-distance","points":[[1,1,1],[3,1,1]],"threshold_m":0.1},
  {"op":"rank-points","points":[[1,1,1],[3,1,1]],"threshold_m":0.1,"limit":1}
]
'@ | python -B -m experiments.paper_backends.lab $project --part A002
```

原生 OpenVDB 可装在单独的 conda-forge Python 环境中，例如 `conda create -n angrid-vdb -c conda-forge python=3.12 openvdb=13.0.0`。把 `ANGRID_OPENVDB_PYTHON` 设为该环境的 Python 可执行文件即可从普通项目解释器运行子进程批查询。若直接在装有绑定的解释器运行，可使用 `NativeMaterialGrid` 常驻同一个格，跨批次复用。[原生接口](native_vdb.py)

```powershell
'{"op":"material-vdb","coordinates":[[0,0,0],[8,8,8]]}' | python -B -m experiments.paper_backends.lab $project --part A002
python -B -m experiments.paper_backends.verify_archive --results-root '../AI + GEOMETRY/result'
python -B -m pytest -q experiments/paper_backends
```

## 验证边界

第 07 题方体、球体和第 09 题开放曲面提供三个真实资产。逐地址对照覆盖 374,491 个不同深度的地址；另用最细层格面交点枚举核对 87 条线段。方体在分辨率 6 下重建出 152 个顶点、300 个三角面，包围盒各边 2.5 m，体积 15.625 m³。8 mm 缝隙夹具则复现两种结论：在槽中心源面距离为 +4 mm，粗格重建把两个部件连成一个闭壳。测试对象是历史资产上的派生查询；十题历史求解没有使用这些实验操作，此处不报告整题加速或 token 节省。[逐项结果与资产指纹](archive_results.json) · [闭壳与薄槽回归](test_surface.py)
