"""Small, independently verifiable facts retained for review of geometry calls."""

import math


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def vector(value, size):
    return isinstance(value, (list, tuple)) and len(value) == size and all(finite(item) for item in value)


def identifier(value):
    return isinstance(value, str) and bool(value) and not value.endswith("…")


def _member(value):
    if isinstance(value, dict) and all(identifier(value.get(k)) for k in ("entity_id", "part_id")):
        return {k: value[k] for k in ("entity_id", "part_id")}


_INTERVALS = ("contact_intervals_deg", "overlap_intervals_deg", "unresolved_intervals_deg")


def _intervals(record, angle_range=None):
    cleaned = {}
    intact = True
    for key in _INTERVALS:
        rows = record.get(key)
        valid = []
        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, dict):
                    continue
                lo, hi = row.get("start_deg"), row.get("end_deg")
                left, right = row.get("include_start"), row.get("include_end")
                in_range = (finite(lo) and finite(hi) and
                            (angle_range is None or
                             angle_range[0] <= lo <= angle_range[1] and angle_range[0] <= hi <= angle_range[1]))
                if (in_range and type(left) is bool and type(right) is bool
                        and (lo < hi or (lo == hi and left and right))):
                    valid.append({k: row[k] for k in ("start_deg", "end_deg", "include_start", "include_end")})
        intact &= isinstance(rows, list) and len(valid) == len(rows)
        cleaned[key] = valid
    return cleaned, intact


def rotation_evidence(args, result, call_id):
    angle_range = result.get("angle_range_deg")
    bounded_range = angle_range if (vector(angle_range, 2) and angle_range[0] <= angle_range[1]) else None
    intervals, intact = _intervals(result, bounded_range)
    complete = intact and result.get("complete") is True and not intervals["unresolved_intervals_deg"]
    pairs = []
    for pair in result.get("pairs", []) if isinstance(result.get("pairs"), list) else []:
        if not isinstance(pair, dict):
            continue
        moving, obstacle = _member(pair.get("moving")), _member(pair.get("obstacle"))
        if not moving or not obstacle:
            continue
        pair_intervals, pair_intact = _intervals(pair, bounded_range)
        pairs.append({"moving": moving, "obstacle": obstacle, **pair_intervals,
                      "complete": pair.get("complete") is True and pair_intact and not pair_intervals["unresolved_intervals_deg"]})
    moving = [_member(member) for member in args.get("moving", [])] if isinstance(args.get("moving"), list) else []
    obstacles = [_member(member) for member in args.get("obstacles", [])] if isinstance(args.get("obstacles"), list) else []
    expected = {(tuple(a.items()), tuple(b.items())) for a in moving if a for b in obstacles if b}
    found = {(tuple(pair["moving"].items()), tuple(pair["obstacle"].items())) for pair in pairs}
    pair_coverage_complete = bool(expected) and len(found) == len(pairs) and found == expected
    complete &= pair_coverage_complete
    overlap, contact = intervals["overlap_intervals_deg"], intervals["contact_intervals_deg"]
    outcome = ("unavailable" if not intact else "overlap" if overlap else "contact" if contact else
               "clear" if complete else "unresolved")
    pivot, axis = result.get("pivot_m"), result.get("axis")
    if not (bounded_range and vector(pivot, 3)
            and vector(axis, 3) and any(axis) and finite(result.get("reference_angle_deg"))):
        return {"kind": "rotation_sweep", "outcome": "unavailable"}
    focus = bounded_range[0]
    if overlap or contact:
        interval = (overlap or contact)[0]
        focus = (interval["start_deg"] + interval["end_deg"]) / 2 if overlap or not interval["include_start"] else interval["start_deg"]
    motion = {key: result[key] for key in ("pivot_m", "axis", "reference_angle_deg", "angle_range_deg")}
    first = result.get("first_contact_deg")
    if not (finite(first) and bounded_range[0] <= first <= bounded_range[1]):
        first = None
    motion.update(**intervals, moving=moving, obstacles=obstacles, complete=complete,
                  pair_coverage_complete=pair_coverage_complete,
                  first_contact_deg=first if finite(first) else None,
                  focus_angle_deg=focus, call_id=call_id, pairs=pairs)
    return {"kind": "rotation_sweep", "outcome": outcome, "motion": motion, "focus_angle_deg": focus}


def _point_text(point):
    return "(" + ", ".join(f"{v:.6g}" for v in point) + ") m"


def evidence_text(tool, result, receipt):
    """Give verdict and supporting observation distinct jobs in history and chat."""
    verdict, basis = [], []
    if receipt.get("outcome") == "failed":
        verdict.append("调用失败，未形成几何结论")
    elif receipt.get("outcome") == "running":
        return {}
    elif receipt.get("outcome") == "unavailable":
        basis.append("历史摘要未保留足以复核的完整结果字段")
    elif tool == "query_entity_relation":
        terms = {"disjoint": "分离", "touching": "接触", "overlap": "重叠", "overlapping": "重叠",
                 "a_within_b": "A 在 B 内", "b_within_a": "B 在 A 内", "undetermined": "未确定",
                 "equal": "重合", "point": "点", "line": "线", "area": "面", "none": "无交集"}
        for key, title in (("solid_relation", "实体关系 "), ("boundary_relation", "边界关系 ")):
            value = result.get(key)
            if isinstance(value, str):
                verdict.append(title + terms.get(value, value))
        if type(result.get("interiors_overlap")) is bool:
            verdict.append("实体内部重叠" if result["interiors_overlap"] else "实体内部未重叠")
        if result.get("boundary_complete") is False:
            verdict.append("边界判定未完成")
        witness = result.get("boundary_witness")
        if isinstance(witness, dict):
            faces = [f"{witness['part_' + side + '_id']} 面 {witness['face_' + side]}" for side in ("a", "b")
                     if identifier(witness.get('part_' + side + '_id')) and type(witness.get('face_' + side)) is int]
            points = witness.get("points_m")
            if len(faces) == 2:
                basis.append(" 与 ".join(faces))
            if isinstance(points, list) and points and vector(points[0], 3):
                basis.append("见证点 " + _point_text(points[0]))
        if not basis and type(result.get("visited_pairs")) is int:
            basis.append(f"已访问 {result['visited_pairs']} 对节点")
        for key, label in (("candidate_pairs_checked", "检查候选节点对"), ("triangle_pairs_tested", "测试三角面对")):
            if type(result.get(key)) is int:
                basis.append(f"{label} {result[key]}")
        reason = result.get("stop_reason")
        if isinstance(reason, str) and reason not in ("exact_occupancy_relation", "exact_distance", "tolerance_reached", "threshold_decided"):
            basis.append(f"停止原因 {reason}")
    elif tool == "motion-check-rotation":
        motion = receipt.get("motion", {})
        labels = {"overlap": "旋转范围内发生穿入", "clear": "请求角度范围内无接触或穿入",
                  "contact": "旋转范围内有接触", "unresolved": "旋转关系未决",
                  "unavailable": "历史数据不足以确定旋转区间"}
        verdict.append(labels.get(receipt.get("outcome"), "旋转关系未决"))
        first = motion.get("first_contact_deg")
        if finite(first):
            verdict.append(f"首次接触 {first:.6g}°")
        for pair in motion.get("pairs", []):
            a, b = pair['moving'], pair['obstacle']
            label = f"{a['entity_id']}/{a['part_id']} 与 {b['entity_id']}/{b['part_id']}"
            intervals = pair['overlap_intervals_deg'] or pair['contact_intervals_deg']
            if intervals:
                record = intervals[0]
                lo, hi = record['start_deg'], record['end_deg']
                bounds = ('[' if record['include_start'] else '(') + f"{lo:.6g}°, {hi:.6g}°" + (']' if record['include_end'] else ')')
                basis.append(f"{label} {'穿入' if pair['overlap_intervals_deg'] else '接触'} {bounds}")
            elif pair['complete']:
                basis.append(f"{label} 全程分离")
            elif pair['unresolved_intervals_deg']:
                basis.append(f"{label} 存在未决区间")
            if len(basis) == 3:
                break
        if not motion.get("pair_coverage_complete"):
            basis.append("历史记录未保留完整的逐对象区间")
    elif trace := receipt.get("operation_trace"):
        if tool == "geometry-select-cells":
            verdict.append(f"选中 {trace['selected_count']} 格")
        elif tool == "geometry-measure-cells":
            volume = result.get("volume_interval_m3")
            if vector(volume, 2):
                verdict.append(f"材料体积 [{volume[0]:.6g}, {volume[1]:.6g}] m³")
        elif tool == "geometry-check-cell-passage":
            status = result.get("status")
            labels = {"through": "空域贯通", "blocked": "空域阻断", "unresolved": "空域贯通未决"}
            if status in labels:
                verdict.append(labels[status])
            reasons = {"confirmed_empty_path": "路径仅经过已证实的空格",
                       "path_uses_uncertain_cells": "候选路径经过待核实格",
                       "contact_budget_reached": "共面邻接检查达到预算",
                       "no_possible_path": "限定区域内没有连接两端面的候选路径"}
            if result.get("stop_reason") in reasons:
                basis.append(reasons[result["stop_reason"]])
        basis.append(f"记录 {trace['event_count']} 个事件")
        if trace.get("traversal_complete") is False:
            basis.append("仍有待查区域")
    elif receipt.get('kind') in ('octree_observation', 'octree_refinement'):
        recursion = receipt.get('recursion', {})
        for key, label, unit in (("returned_nodes", "观察", "格"), ("splits", "细分", "格"), ("target_cell_size_m", "目标格宽", "m")):
            if finite(recursion.get(key)):
                verdict.append(f"{label} {recursion[key]:g} {unit}")
        root = recursion.get('resolved_root')
        if isinstance(root, dict) and all(type(root.get(k)) is int for k in ('depth','morton')):
            basis.append(f"起点 D{root['depth']} / Morton {root['morton']}")
        if recursion.get('complete') is False or recursion.get('met_surface_resolution') is False:
            basis.append('仍有未决区域')
        if receipt.get('omitted_cells'):
            basis.append(f"回放附件省略 {receipt['omitted_cells']} 格")
    else:
        section = result.get('section') if isinstance(result.get('section'), dict) else result
        for key, title, unit in (("projected_area_m2", "投影面积", "m²"), ("section_area_m2", "截面积", "m²"),
                                 ("volume_m3", "体积", "m³"), ("distance_m", "距离", "m"), ("outside_area_m2", "超出面积", "m²")):
            if finite(section.get(key)):
                verdict.append(f"{title} {section[key]:.6g} {unit}")
        distance = result.get('distance_interval_m')
        if vector(distance, 2):
            verdict.append(f"距离 [{distance[0]:.6g}, {distance[1]:.6g}] m")
        dims = result.get('source_geometry_dimensions_m')
        if vector(dims, 3):
            verdict.append('源几何尺寸 ' + ' × '.join(f'{v:.6g}' for v in dims) + ' m')
        bounds = result.get('source_geometry_bounds_world_m')
        if isinstance(bounds, dict) and vector(bounds.get('min'), 3) and vector(bounds.get('max'), 3):
            basis.append(f"世界包围盒 {_point_text(bounds['min'])} 至 {_point_text(bounds['max'])}")
        for label, field in (("最近点", "nearest_point_world_m"), ("区域外见证点", "outside_witness_world_m")):
            if vector(result.get(field), 3):
                basis.append(f"{label} {_point_text(result[field])}")
        if type(section.get('triangles_tested')) is int:
            basis.append(f"已检验 {section['triangles_tested']} 个三角面")
        geometry = receipt.get("evidence", {})
        if isinstance(geometry, dict):
            counts = []
            for key, label in (("points", "个坐标见证"), ("segments", "条空间线段"),
                               ("polygons", "条空间轮廓"), ("xy_segments", "条平面距离线")):
                items = geometry.get(key)
                if isinstance(items, list) and items:
                    counts.append(f"{len(items)} {label}")
            if counts:
                basis.append("回放几何 " + "、".join(counts))
    return {key: ' · '.join(parts) for key, parts in (("result_summary", verdict), ("evidence_summary", basis)) if parts}
