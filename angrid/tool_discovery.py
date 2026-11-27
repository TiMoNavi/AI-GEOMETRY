"""Search summaries from the running workbench's tool catalog."""

import re


_WORDS = re.compile(r"[a-z0-9]+|[\u3400-\u9fff]+")
_STOP_WORDS = set(
    "a an and are as at be by can do does for from how i in into is it me of on or "
    "please that the these this to tool tools using with".split()
)

_ENGLISH_ALIASES = {
    "door": "projection gate",
    "doorway": "projection gate",
    "wall": "components section observe cells",
    "window": "components section observe cells",
    "picture": "components section observe cells",
    "painting": "components section observe cells",
    "rocket": "recesses section observe cells",
    "launchpad": "recesses section observe cells",
    "interface": "recesses section observe cells",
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
    "docking": "recesses section observe cells",
    "dock": "recesses section observe cells",
    "mating": "recesses section observe cells",
    "complementary": "recesses section observe cells",
    "socket": "recesses section",
    "register": "match planar landmarks",
    "align": "match landmarks",
    "correspondences": "match landmarks",
    "recognize": "analyze components observe cells",
    "distinguish": "analyze components observe cells",
    "frame": "components section",
}

# Translate query vocabulary into words used by the catalog. These are concepts,
# so a new command can match without adding its ID to a separate directory.
_QUERY_TERMS = {
    "投影 占地": "projection",
    "门洞 门口 距门": "projection gate",
    "距离 距门 间距 多远": "distance",
    "边缘 轮廓": "boundary rim",
    "间隙 净距": "clearance relation",
    "面积": "area",
    "表面积": "surface area",
    "体积": "volume",
    "截面 剖面 切片": "section",
    "测量 测算": "measure",
    "查找 搜寻 寻找": "find",
    "切开 切割 分割": "split",
    "凹槽 凹陷": "recesses",
    "旋转 转动": "rotate",
    "平移 移动 挪动 挪到": "translate",
    "碰撞 扫掠 干涉": "motion check contact",
    "开门 推门 关门 合页 铰接": "rotation motion check",
    "挡住 堵住 受阻 被挡 碰到 撞上 卡住": "motion check contact",
    "插入 插进 推入 直线运动 推拉门 移门 滑动": "motion check translation",
    "沿途 沿程 全程 中途": "continuous motion",
    "接口 对接 互补": "recesses section observe cells",
    "凹口 槽口 插孔 插座": "recesses section",
    "凸起 凸台 接合面": "surface levels section",
    "配准 对齐 对应点 匹配点 点集": "match planar landmarks",
    "区分 辨认 识别 分辨 匿名": "analyze components observe cells",
    "墙面 画框 窗框 相框 门框": "components section",
    "墙 窗 窗户 窗口 画 画框 墙画 图片 海报": "analyze components observe cells section",
    "开门 关门 合页 铰接": "rotation motion check",
    "不能打开 能不能打开 可以打开 打不开 会不会挡住 挡住开门 开门受阻": "rotation motion check contact",
    "推拉门 移门 滑动门 拉门": "translation motion check",
    "角度 夹角": "angle",
    "八叉树 递归": "octree",
    "体素": "voxel",
    "叶格 叶子 叶节点 叶结点 单元格": "cell leaf",
    "观察 格子": "observe cells",
    "面片 表面": "surface",
    "细化 加密": "refine",
    "区域 局部": "region",
    "包围盒 边界盒": "bounds",
    "状态 快照": "state read",
    "历史 记录": "history",
    "撤销 回退": "undo",
    "重做 恢复": "redo",
    "分支 副本": "branch",
    "项目 工程": "project",
    "导入 载入": "import",
    "导出": "export",
    "截图 视图": "view capture",
    "资产": "asset",
    "部件 零件": "part parts",
    "装配 组装": "assembly",
    "选中 选择": "select",
    "钻孔 开孔": "hole",
    "预览": "preview",
    "创建 新建": "create",
    "参数化": "parametric",
    "平面": "plane planar",
    "读取 读回": "read",
}


def _words(text):
    return set(_WORDS.findall(text.casefold())) - _STOP_WORDS


def search_tools(definitions, query, limit=6):
    """Return matching summaries in deterministic relevance and then name order."""
    if not isinstance(query, str) or not query.strip():
        raise ValueError("query must be a non-empty string")
    if type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError("limit must be an integer from 1 to 20")

    query = query.strip().casefold()
    terms = _words(query)
    for word in terms.copy():
        terms.update(_ENGLISH_ALIASES.get(word, "").split())
    for phrases, words in _QUERY_TERMS.items():
        if any(phrase in query for phrase in phrases.split()):
            terms.update(words.split())
    # A door can be a static distance reference or a hinged moving body.
    sliding_door = any(word in query for word in ("推拉门", "移门", "滑动门", "拉门"))
    hinged_door = (("门" in query and any(word in query for word in ("打开", "开启", "闭合", "开多大", "开到", "能不能开", "能开吗", "打不开")))
                   or ("door" in terms and terms.intersection({"open", "opening", "close", "shut", "blocked"})))
    if sliding_door:
        terms.discard("rotation")
        terms.update(("translation", "motion", "check"))
    elif hinged_door and not terms.intersection({"translation", "distance"}):
        terms.update(("rotation", "motion", "check"))

    matches = []
    for definition in definitions:
        name = definition["name"]
        title = definition.get("title") or name
        description = definition.get("description", "")
        name_words = _words(name) | _words(title)
        schema_fields = definition.get("inputSchema", {}).get("properties", {})
        score = (6 * len(terms & name_words)
                 + 2 * len(terms & _words(description))
                 + len(terms & _words(" ".join(schema_fields)))
                 + len(terms & _words(definition.get("tool_group", ""))))
        exact = query in (name.casefold(), title.casefold())
        if exact or score:
            matches.append((exact, score, name, definition))
    matches.sort(key=lambda match: (not match[0], -match[1], match[2]))

    summaries = []
    for _, _, name, definition in matches[:limit]:
        summary = {key: definition[key] for key in
                   ("description", "effect", "scope", "tool_group", "octree_usage") if key in definition}
        summary.update(name=name, title=definition.get("title") or name,
                       readOnlyHint=definition.get("annotations", {}).get("readOnlyHint"))
        summaries.append(summary)
    return summaries
