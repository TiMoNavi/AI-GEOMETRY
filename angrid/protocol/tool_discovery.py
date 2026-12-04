"""Search summaries from the running workbench's tool catalog."""

import re

from .tools import AGENT_DIAGNOSTIC_TOOLS, TOOL_REGISTRY


_WORDS = re.compile(r"[a-z0-9]+|[\u3400-\u9fff]+")
_IDENTIFIERS = re.compile(r"[a-z0-9_-]+")
_EXCLUDED_SOURCE = re.compile(
    r"(?:禁止|无需|不要|避免|不)(?:使用|用|读取|读)?(?:原始网格|源网格|源曲面|源面|三角面)"
    r"|\b(?:without|no|avoid|do not use)\s+(?:the\s+)?(?:source\s+)?(?:mesh|triangles)\b"
)
_STOP_WORDS = set(
    "a an and are as at be by can do does for from how i in into is it me of on or "
    "please that the these this to tool tools using with".split()
)

# Technical names for explicit spatial diagnostics, in local asset coordinates.
_SPATIAL_ALIASES = {
    "openvdb": "material-vdb", "vdb": "material-vdb", "批量查询最细格材料": "material-vdb",
    "hdda": "trace-segment", "分层射线": "trace-segment", "线段材料区间": "trace-segment",
    "射线穿越材料区间": "trace-segment", "追踪线段穿过的材料区间": "trace-segment",
    "子树共享统计": "dag-stats", "dag选格": "select-dag", "砖页选格": "select-brick",
    "有符号距离场": "signed-distance", "sdf": "signed-distance",
    "dual contouring": "dual-contour", "对偶轮廓重建": "dual-contour",
    "距离场候选点排序": "rank-points",
}


def _spatial_ops(properties):
    return {option["properties"]["op"]["const"] for option in properties.get("operations", {})
            .get("items", {}).get("oneOf", ()) if "const" in option.get("properties", {}).get("op", {})}


_SPATIAL_TOOL = "geometry-query-spatial"
_KNOWN_SPATIAL_OPS = _spatial_ops(TOOL_REGISTRY[_SPATIAL_TOOL].properties)


_PLAN_ID = re.compile(r"(?<![\w-])[a-z][a-z0-9]*(?:[-_][a-z0-9]+)+(?![\w-])", re.ASCII)
_PLAN_UNDECIDED = re.compile(
    r"若|如果|必要时|可选|备选|视情况|考虑|是否|如需|否则|也可|择一|二选一|"
    r"(?:不|未|无)(?:要|需|用|必|能|采用|使用|选择|执行|进行|做|允许|支持|适用)|禁止|避免|跳过|"
    r"不得|不应|不宜|勿|\b(?:if|unless|optional|not|avoid|without|skip|consider)\b", re.ASCII)
_PLAN_ALTERNATIVES = re.compile(r"或者|或改|或用|或选|或做|也可|二选一|择一|\b(?:or|alternatively)\b", re.ASCII)
_PLAN_REFERENCE = re.compile(
    r"复用|引用|已有|上一步|曾经|已经|备忘|示例|原理|可行性|名为|命名|标签|文件名|"
    r"\b(?:reuse|previous|example|named|existing result)\b", re.ASCII)
_PLAN_ACTION = re.compile(r"使用|采用|执行|进行|查询|做|调用|计算|用|遍历|穿越|\b(?:use|run|query|perform|trace|traverse)\b",
                          re.ASCII)
# A technology or a requested output in isolation does not select an executable operation.
_PLAN_ALIASES = {alias: op for alias, op in _SPATIAL_ALIASES.items()
                 if alias not in {"vdb", "openvdb", "sdf", "有符号距离场", "线段材料区间"}}


def planned_operation_ids(steps):
    """Read chosen catalog methods from plan text without treating fallbacks as decisions."""
    known = TOOL_REGISTRY.keys() | _KNOWN_SPATIAL_OPS
    chosen = {}
    for step in steps:
        if not isinstance(step, str):
            continue
        for sentence in re.split(r"[。；;！？!?\n]", step.casefold()):
            if _PLAN_ALTERNATIVES.search(sentence):
                continue
            for clause in re.split(r"[,，]", sentence):
                if _PLAN_UNDECIDED.search(clause) or "或" in clause:
                    break  # A conditional can govern the clauses after its comma.
                if _PLAN_REFERENCE.search(clause):
                    continue
                named = set(_PLAN_ID.findall(clause)) & known
                named.discard(_SPATIAL_TOOL)  # The batch group alone does not choose a measurement.
                if _PLAN_ACTION.search(clause):
                    for alias, op in _PLAN_ALIASES.items():
                        if alias.isascii():
                            matched = re.search(r"(?<![a-z0-9_-])" + re.escape(alias) + r"(?![a-z0-9_-])", clause)
                        else:
                            matched = alias in clause
                        if matched:
                            named.add(op)
                    # In a cell traversal the ray is bounded and the evidence is the stored cell sequence.
                    if ("线段" in clause and re.search(r"穿越|遍历|穿格", clause)
                            and re.search(r"体素|voxel|立方格|叶格|格树|四态", sentence)
                            and not re.search(r"三角|源面|网格", clause)):
                        named.add("trace-segment")
                if len(named) == 1:
                    chosen[next(iter(named))] = None
    return list(chosen)


def _call_signature(definition, spatial_op):
    schema = definition.get("inputSchema", {})
    props = schema.get("properties")
    if props is None or schema.keys() - {"type", "required", "properties", "additionalProperties"}:
        # Conditional and alternative inputs need the complete schema from describe_tool.
        return None
    required = {}
    for name in schema.get("required", ()):
        field = props.get(name)
        if not isinstance(field, dict):
            return None
        if name == "operations" and definition["name"] == _SPATIAL_TOOL:
            field = {k: v for k, v in field.items() if k != "items"}
        elif "properties" in field or "oneOf" in field or "anyOf" in field:
            return None
        required[name] = field
    result = {"required": required}
    envelope = definition.get("required_envelope")
    if envelope is None and not definition.get("annotations", {}).get("readOnlyHint"):
        return None  # Old servers omit write-envelope metadata.
    if envelope:
        result["required_envelope"] = envelope
    optional = [name for name in props if name not in required]
    if optional:
        result["optional"] = optional
    if definition["name"] == _SPATIAL_TOOL:
        if "operations" not in required:
            return None
        options = {}
        for option in props.get("operations", {}).get("items", {}).get("oneOf", ()):
            fields = option.get("properties", {})
            op = fields.get("op", {}).get("const")
            names = option.get("required", ())
            if (not isinstance(op, str) or op in options or "op" not in names
                    or not set(names) <= fields.keys()
                    or option.keys() - {"type", "properties", "required", "additionalProperties"}):
                return None
            if spatial_op is None or op == spatial_op:
                args = [name for name in names if name != "op"]
                if spatial_op is None:
                    options[op] = args
                else:
                    options[op] = {"required": {name: fields[name] for name in args},
                                   "optional": [name for name in fields if name != "op" and name not in args]}
        if not options:
            return None
        result["operations_by_op"] = options
    return result


def _call_template(definition, signature, spatial_op):
    """Build the MCP call_tool arguments using placeholders for task-specific values."""
    arguments = {name: f"<{name}>" for name in signature["required"]}
    arguments.update({name: f"<{name}>" for name in signature.get("required_envelope", ())})
    if "operations_by_op" in signature:
        operation = {"op": spatial_op or "<op>"}
        if spatial_op:
            for name in signature["operations_by_op"][spatial_op]["required"]:
                operation[name] = f"<{name}>"
        arguments["operations"] = [operation]
    template = {"name": definition["name"], "arguments": arguments}
    if definition["name"] in AGENT_DIAGNOSTIC_TOOLS or definition.get("agent_visibility") == "diagnostic":
        template["include_diagnostics"] = True
    return template


# Direct translations of operation and parameter words in the tool catalog.
# These can be used in a task brief without recommending a method for a contest object.
_CATALOG_TERMS = {
    "预览": "preview",
    "提交 应用 写入": "commit",
    "拆分 分割 切开": "split",
    "拆件 拆成 连通拆分": "split components",
    "独立部件 独立件 连通分量 连通部件": "components",
    "子件 子实体": "children components",
    "不连通": "disconnected",
    "部件 零件": "part parts",
    "截图 取景": "capture view",
    "多视图 多视角 正交": "views orthographic",
    "截面 剖面": "section",
    "切片": "slice",
    "测量 测算": "measure",
    "平面": "plane planar",
    "面积": "area",
    "体积": "volume",
    "包围盒 边界盒": "bounds",
    "区域 选区": "region regions",
    "候选格": "candidate cells",
    "排序 优先级 挑选 挑出": "prioritize",
    "体素 立方格": "voxel cells",
    "放置 摆放 实例化": "instantiate",
    "叶格 叶节点": "leaf cell",
    "表面 曲面": "surface",
    "读取 读回": "read",
    "导入 载入": "import",
    "导出": "export",
}

_ENGLISH_ALIASES = {
    "voxel": "cells",
    "connectivity": "group",
    "voxels": "voxel cells",
    "door": "projection gate",
    "doorway": "projection gate",
    "wall": "section projection",
    "window": "section projection",
    "picture": "section projection",
    "painting": "section projection",
    "rocket": "recesses section",
    "launchpad": "recesses section",
    "interface": "recesses section match landmarks",
    "fit": "interface recesses section",
    "footprint": "projection",
    "edge": "boundary",
    "move": "translate",
    "collision": "motion check contact",
    "entities": "entity",
    "leaves": "leaf cell",
    "swing": "motion check rotation",
    "swings": "motion check rotation",
    "hinged": "rotation",
    "blocked": "motion check contact",
    "obstruct": "motion check contact",
    "insertion": "motion check translation",
    "insert": "motion check translation",
    "slide": "motion translation",
    "sliding": "motion translation",
    "rotating": "motion rotation",
    "translating": "motion translation",
    "docking": "recesses section observe cells",
    "dock": "recesses section match landmarks",
    "mating": "recesses section match landmarks",
    "complementary": "recesses section match landmarks",
    "socket": "recesses section",
    "register": "match planar landmarks",
    "align": "match landmarks",
    "correspondences": "match landmarks",
    "recognize": "section projection",
    "distinguish": "section projection",
    "frame": "section projection",
}

# Translate query vocabulary into words used by the catalog. These are concepts,
# so a new command can match without adding its ID to a separate directory.
_QUERY_TERMS = {
    "投影 占地": "projection",
    "占地": "footprint",
    "门洞 门口 距门": "projection gate",
    "距离 距门 间距 多远": "distance",
    "边缘 轮廓": "boundary rim",
    "间隙 净距": "clearance relation",
    "表面积": "surface area",
    "截面 剖面 切片": "section",
    "查找 搜寻 寻找": "find",
    "切开 切割 分割": "split",
    "凹槽 凹陷": "recesses",
    "旋转 转动": "rotate",
    "平移 移动 挪动 挪到": "translate",
    "碰撞 扫掠 干涉": "motion check contact",
    "开门 推门 关门 合页 铰接": "rotation motion check",
    "挡住 堵住 受阻 被挡 碰到 撞上 卡住": "motion check contact",
    "插入 插进 推入 直线运动 推拉门 移门 滑动 竖直下降": "motion check translation",
    "沿途 沿程 全程 中途": "continuous motion",
    "接口 对接 互补": "recesses section match landmarks",
    "凹口 槽口 插孔 插座": "recesses section",
    "凸起 凸台 接合面": "surface levels section",
    "配准 对齐 对应点 匹配点 点集": "match planar landmarks",
    "坐标换算 换系 坐标转换 坐标系 局部坐标 世界坐标": "transform datum",
    "销孔 定位销 配合 榫卯": "mating match features",
    "约束 残差 共轴 共线 共面 平行 垂直 偏距": "constraint residuals",
    "平移求解 求平移 求位移 移动多少 平移多少 移多少 平移对齐": "solve translation",
    "区分 辨认 识别 分辨 匿名": "section projection",
    "墙面 画框 窗框 相框 门框": "section projection",
    "墙 窗 窗户 窗口 画 画框 墙画 图片 海报": "section projection",
    "开门 关门 合页 铰接": "rotation motion check",
    "不能打开 能不能打开 可以打开 打不开 会不会挡住 挡住开门 开门受阻": "rotation motion check contact",
    "推拉门 移门 滑动门 拉门": "translation motion check",
    "角度 夹角": "angle",
    "八叉树 递归": "octree",
    "居中 靠齐": "align cells center",
    "连通 连片 邻接": "group cells connectivity",
    "并集 交集 差集": "combine union intersection difference",
    "拉伸 挤出": "extrude cells",
    "反查 反求 目标截面 等面积截面": "find sections target",
    "越界 越出 超出地板 占地包含": "compare footprints containment outside",
    "裁切 裁剪 保留半空间 保留一侧": "clip half space",
    "线段": "segment",
    "贯通 通孔 盲孔 穿通": "check passage through bounded void",
    "跨层 切层关联 切片追踪": "track layers components",
    "材料交差 三维交差 接触维数 棱接触 点接触 面接触": "compare material dimension contact",
    "拟合基准 拟合平面 拟合轴 拟合点": "fit datum",
    "基准夹角 法向误差": "measure datum angle",
    "叶格 叶子 叶节点 叶结点 单元格": "cell leaf",
    "观察 格子": "observe cells",
    "面片 表面": "surface",
    "细化 加密": "refine",
    "区域 局部": "region",
    "状态 快照": "state read",
    "历史 记录": "history",
    "撤销 回退": "undo",
    "重做 恢复": "redo",
    "分支 副本": "branch",
    "项目 工程": "project",
    "截图 视图 拼图 多面图 隔离观察": "view capture",
    "资产": "asset",
    "批量实例化 批量摆放 重复阵列 装配阵列": "batch instantiate assets placement",
    "角点 枢点 旋转中心 地板前左角 支撑边界": "locate cell anchor",
    "装配 组装": "assembly",
    "批量 实例化 布置阵列": "batch instantiate",
    "选中 选择": "select",
    "钻孔 开孔": "hole",
    "创建 新建": "create",
    "参数化": "parametric",
}


def _words(text):
    return set(_WORDS.findall(text.casefold())) - _STOP_WORDS


def _geometry_preferences(query, words, terms, *, source, motion):
    """Prefer tools implementing the requested predicate, using literal words before catalog aliases."""
    def mentions(chinese, english):
        return any(s in query for s in chinese.split()) or bool(words.intersection(english.split()))

    if (mentions("开门 关门 旋转 门扇扫掠", "swing rotation rotating") and "translation" not in terms
            and (mentions("停滞 补证 换方法 后续取证", "stalled followup")
                 or ("jev" in words and mentions("下一步", "next")))):
        return ("motion-check-rotation",)
    if mentions("候选格排序 选区排序 限额选格 优先查哪格", "jev") or {"rank", "regions"} <= words:
        return ("geometry-prioritize-cell-regions",)
    if mentions("轮廓 圆窗 开孔 通孔 带孔", "profile profiles aperture") and mentions(
            "联动 改形 参数化 等面积 挤出", "linked parametric rebuild extrude"):
        return ("geometry-edit-linked-profiles",)
    if (mentions("裁剪 切除 切平 切分 对切 封口", "clip cut bisect cap")
            and mentions("网格 曲面 原面 封口 保真 切平", "mesh triangles surface cap fidelity")):
        return ("geometry-split-part",)
    if (mentions("平面 顶面 端面 侧面 面片", "planar face patch")
            and mentions("抬高 拉高 提高 平移 移动 偏移", "raise offset move")):
        return ("geometry-offset-planar-patch", "geometry-inspect-planar-patch")
    if mentions("拆件 连通拆分", "") or (mentions("拆分 分离", "split separate detach")
                                       and mentions("连通 分量 独立件", "disconnected components")):
        if mentions("预览 查看 检查", "preview inspect"):
            return ("geometry-preview-split-components", "geometry-split-components")
        return ("geometry-split-components", "geometry-preview-split-components")
    if (mentions("截面 剖面", "section sections") and "area" in terms
            and mentions("反查 反求 目标 等面积 高度", "find target height heights")):
        return ("geometry-find-section",) if source else ("geometry-find-cell-sections",)
    if (mentions("轮廓 截面", "contour contours section")
            and mentions("配准 对应 对接 插脚 匹配", "match register registration mating pins sockets")):
        return ("geometry-match-section-contours",)
    if ("translation" in terms and motion
            and mentions("承托 终点接触 末端接触 面接触", "seating support")):
        return ("motion-check-translation",)
    if motion and mentions("亚格 精确 首次 首触", "indexed precise subvoxel"):
        if "rotation" in terms:
            return ("motion-check-rotation",)
        if "translation" in terms:
            return ("motion-check-translation",)
    if "export" in terms:
        if mentions("网格 模型", "mesh geometry model") and not mentions("位姿 原节点", "posed hierarchy"):
            return ("model-export-geometry",)
        return ()
    if mentions("角点 枢点 旋转中心 前左角", "pivot corner") and not motion:
        return ("geometry-locate-cell-anchor",)
    if mentions("包围盒 边界盒 粗定位 初始范围", "aabb envelope") or "bounding box" in query:
        return ("query_entity_bounds",) if source else ("geometry-locate-bounds",)
    if mentions("批量实例化 批量摆放 重复阵列 装配阵列", "batch array") and "constraint" not in terms:
        return ("model-instantiate-geometry-assets",)
    if "volume" in terms and mentions("网格 封闭 曲面", "mesh closed triangulated"):
        return ("geometry-measure-volume",)
    if ("volume" in terms and not source
            and mentions("容差 体积界 续查 误差 递归 收敛", "tolerance bounds resume uncertainty converge refine")):
        return ("geometry-bound-cell-volume", "geometry-measure-cells")
    projection = mentions("投影 占地", "projection projected footprint") or "project onto" in query
    gap = mentions("距离 间距 净距 间隙 多远", "distance clearance gap apart")
    opening = mentions("门洞 门口 宿主墙 墙体开口 墙面开口", "doorway") or {"wall", "opening"} <= words
    segment_given = mentions("给定线段 已知线段 给定端点 已知端点", "endpoints")
    if opening and not source and not segment_given and (gap or "距门" in query):
        return ("geometry-measure-cell-opening-distance", "geometry-measure-cell-footprint-distance")
    if opening and not source and segment_given and gap:
        return ("geometry-measure-cell-footprint-distance",)
    if projection:
        if gap or terms.intersection({"extrude", "clip"}):
            return ()
        arbitrary_plane = mentions("斜面 斜平面 任意平面 指定平面", "oblique tilted arbitrary")
        containment = terms.intersection({"containment", "outside"}) or mentions(
            "包含 越界 越出 完全位于 全部位于", "covers contains contained overhang")
        if containment or mentions("重叠 交叠", "overlap overlaps"):
            if source or arbitrary_plane or (containment and not mentions("体素 格子", "voxel voxelized cell cells")):
                return ("geometry-query-projection-containment",)
            if containment:
                return ("geometry-compare-cell-footprints", "geometry-query-projection-containment")
            return ("geometry-compare-cell-footprints",)
        outline = mentions("轮廓 顶点 边界环", "silhouette contour vertices rings")
        if arbitrary_plane or source or outline:
            return ("geometry-measure-projection",)
        if "area" in terms or "projection" in words or "投影" in query:
            return ("geometry-measure-cells", "geometry-measure-projection")
    if motion or mentions("运动过程 扫掠 运动路径", "motion moving sweep trajectory"):
        return ()
    spatial_contact = mentions("接触 干涉 重叠 穿入 穿墙 相切 碰撞 相交",
                               "touch touching contact overlap overlapping intersect interference collision collide")
    if spatial_contact and not projection and not mentions("截面 剖面", "mating section"):
        if mentions("脚底 椅脚 支撑面 落地 脚垫", "foot bottom bearing pad"):
            return ("geometry-measure-cell-support-contact", "geometry-compare-cell-material")
        return (("query_entity_relation",) if source else
                ("geometry-compare-cell-material", "query_entity_relation"))
    doorway = mentions("门洞 门口 距门", "gate doorway")
    if gap and not projection and not doorway and "constraint" not in terms:
        if "point" in words or "点到" in query:
            return ("query_point_to_part",)
        if source or mentions("表面 曲面", "surface surfaces"):
            return ("query_entity_relation", "geometry-measure-cell-clearance")
        return ("geometry-measure-cell-clearance", "query_entity_relation")
    if not source:
        if mentions("字符切片 字符截面 文本切片", "ascii") or "text slice" in query:
            return ("geometry-select-cells",)
        layer_samples = mentions("不同高度 跨层 各高度 各层 切层关联 多层截面", "layers heights")
        if layer_samples and mentions("部件 支撑 分量 关联 追踪 分裂 合并", "parts components merge split track"):
            return ("geometry-track-cell-layers", "geometry-group-cells")
        local_observation = mentions("局部", "local") and mentions("查看 观察 递归 放大", "inspect observe")
        if local_observation or mentions("粗到细 识别 辨认 分辨 区分", "identify recognize distinguish"):
            return ("geometry-select-cells", "geometry-track-cell-layers", "geometry-measure-section")
    return ()


def visible_tools(definitions, *, include_diagnostics=False):
    """Select operations available to ordinary Agent discovery."""
    if type(include_diagnostics) is not bool:
        raise ValueError("include_diagnostics must be a boolean")
    if include_diagnostics:
        return list(definitions)
    return [definition for definition in definitions
            if definition["name"] not in AGENT_DIAGNOSTIC_TOOLS and definition.get("agent_visibility") != "diagnostic"]


def _guided_terms(query, words):
    terms = set(words)
    for word in terms.copy():
        terms.update(_ENGLISH_ALIASES.get(word, "").split())
    for phrases, aliases in _QUERY_TERMS.items():
        if any(phrase in query for phrase in phrases.split()):
            terms.update(aliases.split())
    # A door can be a static distance reference or a hinged moving body.
    sliding_door = any(word in query for word in ("推拉门", "移门", "滑动门", "拉门"))
    hinged_door = (("门" in query and any(word in query for word in ("打开", "开启", "闭合", "开多大", "开到", "能不能开", "能开吗", "打不开")))
                   or ("door" in terms and terms.intersection({"open", "opening", "close", "shut", "blocked"})))
    if sliding_door:
        terms.discard("rotation")
        terms.update(("translation", "motion", "check"))
    elif hinged_door and not terms.intersection({"translation", "distance"}):
        terms.update(("rotation", "motion", "check"))

    source_terms = _EXCLUDED_SOURCE.sub("", query)
    source_requested = (any(word in source_terms for word in ("源面", "源网格", "原始网格", "源曲面", "三角面"))
                        or bool(_words(source_terms).intersection({"source", "mesh", "triangles"})))
    if source_requested:
        terms.add("source")
    footprint_test = ("footprint" in terms and
                      (bool(terms.intersection({"outside", "containment"}))
                       or ("distance" in terms and bool(terms.intersection({"segment", "gate"})))))
    motion_test = "motion" in terms and bool(terms.intersection({"translation", "rotation"}))
    mating_test = "mating" in terms and "features" in terms
    voxel_query = "voxel" in terms or ((footprint_test or motion_test or mating_test) and not source_requested)
    if voxel_query:
        terms.add("cells")
    if (voxel_query and terms.intersection({"projection", "section", "volume", "area"})
            and not terms.intersection({"find", "target", "containment", "outside", "clip"})):
        terms.add("measure")
    preferred = _geometry_preferences(query, words, terms, source=source_requested, motion=motion_test)
    return terms, preferred, voxel_query


def search_tools(definitions, query, limit=6, include_diagnostics=False, *, literal_only=False):
    """Return matching summaries in deterministic relevance and then name order."""
    if not isinstance(query, str) or not query.strip():
        raise ValueError("query must be a non-empty string")
    if type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError("limit must be an integer from 1 to 20")
    query = query.strip().casefold()
    definitions = list(definitions)
    # An exact operation ID asks about availability in the connected catalog.
    # Include this client's known IDs so an older server cannot silently replace a missing operation.
    known_ids = TOOL_REGISTRY.keys() | {d["name"].casefold() for d in definitions}
    exact_id = query in known_ids
    identifiers = set(_IDENTIFIERS.findall(query)) if literal_only and not exact_id else set()
    named_ids = known_ids & identifiers
    named_id = next(iter(named_ids)) if len(named_ids) == 1 else None
    definitions = visible_tools(definitions, include_diagnostics=include_diagnostics)
    spatial_op = None
    if exact_id:
        definitions = [d for d in definitions if d["name"].casefold() == query]
    else:
        # Suboperation availability comes from the connected profile's schema, including older servers.
        op = _SPATIAL_ALIASES.get(query, query.replace(" ", "-"))
        if op in _KNOWN_SPATIAL_OPS:
            spatial_op = op
            definitions = [d for d in definitions if d["name"] == _SPATIAL_TOOL
                           and op in _spatial_ops(d.get("inputSchema", {}).get("properties", {}))]
            query = _SPATIAL_TOOL
    words = _words(query)
    for phrases, translations in _CATALOG_TERMS.items():
        if any(phrase in query for phrase in phrases.split()):
            words.update(translations.split())
    observation_requested = literal_only and not words.isdisjoint({
        "capture", "distinguish", "inspect", "measure", "observe", "preview", "prioritize", "rank", "read",
    })
    preview_only = "preview" in words and words.isdisjoint({"apply", "commit", "write"})
    terms, preferred, voxel_query = (words, (), False) if literal_only else _guided_terms(query, words)
    # A single placement is exactly one row of the batch operation. Keep the old
    # ID callable and searchable by name, and recommend it on older servers.
    single_placement = "instantiate_geometry_asset"
    batch_placement = "model-instantiate-geometry-assets"
    catalog_names = {definition["name"] for definition in definitions}
    merge_placements = not exact_id and {single_placement, batch_placement} <= catalog_names
    matches = []
    for definition in definitions:
        name = definition["name"]
        if merge_placements and name == single_placement:
            continue
        title = definition.get("title") or name
        description = definition.get("description", "")
        name_words = _words(name) | _words(title)
        if merge_placements and name == batch_placement:
            name_words.update(_words(single_placement))
        schema_fields = definition.get("inputSchema", {}).get("properties", {})
        score = (6 * len(terms & name_words)
                 + 2 * len(terms & _words(description))
                 + len(terms & _words(" ".join(schema_fields)))
                 + len(terms & _words(definition.get("tool_group", ""))))
        if literal_only:
            # In names such as geometry-preview-split-components, preview is the action.
            # A plain split request should instead rank the tool that performs the split.
            operation = name.partition("-")[2] or name
            action = re.split("[-_]", operation, maxsplit=1)[0]
            writes = definition.get("annotations", {}).get("readOnlyHint") is False
            if writes and not exact_id and (preview_only or (observation_requested and action not in terms)):
                # An incidental noun such as "cell" or "frame" does not request an edit.
                continue
            if action in terms:
                score += 6
        exact = query in (name.casefold(), title.casefold())
        if voxel_query and terms.intersection({"cells"}) and name_words.intersection({"cells", "cell"}):
            if definition.get("agent_visibility") == "default":
                score += 8
        if exact or score or name in preferred:
            rank = preferred.index(name) if name in preferred else len(preferred)
            matches.append((exact, rank, score, name, definition))
    matches.sort(key=lambda match: (not match[0], match[1], -match[2], match[3]))

    summaries = []
    for exact, _, _, name, definition in matches[:limit]:
        summary = {key: definition[key] for key in
                   ("description", "effect", "scope", "tool_group", "octree_usage", "agent_visibility")
                   if key in definition}
        if name in AGENT_DIAGNOSTIC_TOOLS:
            summary["agent_visibility"] = "diagnostic"
        summary.update(name=name, title=definition.get("title") or name,
                       readOnlyHint=definition.get("annotations", {}).get("readOnlyHint"))
        named_read = name.casefold() == named_id and summary["readOnlyHint"] is True
        if literal_only and ((exact and (exact_id or spatial_op)) or named_read):
            signature_op = spatial_op
            if named_read and name == _SPATIAL_TOOL:
                available = _spatial_ops(definition.get("inputSchema", {}).get("properties", {}))
                named_ops = identifiers & (available | _KNOWN_SPATIAL_OPS)
                if len(named_ops) == 1 and named_ops <= available:
                    signature_op = next(iter(named_ops))
            signature = _call_signature(definition, signature_op)
            if signature is not None:
                summary["call_signature"] = signature
                summary["call_template"] = _call_template(definition, signature, signature_op)
        summaries.append(summary)
    return summaries
