export const actionNames: Record<string, string> = {
  visit: "访问", read: "读取", expand: "展开", descend: "进入子格", prune: "剪枝", select: "选中",
  accept: "保留候选", reject: "排除候选", measure: "测量", emit: "输出", accumulate: "累计",
  defer: "留待续查", stop: "停止计算", search: "搜索候选", path: "核对路径",
};

export const reasonNames: Record<string, string> = {
  compare_outer_bounds: "比较两个候选格的外包范围", lower_bound_reaches_witness: "剩余候选的下界已达到材料见证上界",
  lower_bound_exceeds_witness: "候选格对无法改进现有上界", moving_cell_empty: "移动侧候选格为空",
  obstacle_cell_empty: "固定侧候选格为空", uncertain_cells_cannot_improve_bound: "这组待定格无法收紧已有的距离界",
  selection_covered: "已遍历选区", outside_slice: "切片范围之外", outside_selection: "选区之外", target_depth: "已到目标深度",
  confirmed_empty_path: "路径全程经过已确认的空格", path_uses_uncertain_cells: "路径经过待核实格",
  contact_budget_reached: "邻接检查达到了预算", no_possible_path: "限定区域内没有连接两端面的路径",
  node_budget_reached: "已用完节点预算", pair_budget_reached: "已用完格对检查预算",
  selection_budget_reached: "已用完选区读取预算", triangle_budget_reached: "已用完三角面检查预算",
};

export function eventMeasurements(event: Record<string, unknown>) {
  const metrics: string[] = [];
  for (const [key, label, legacy] of [
    ["lower_bound_m", "当前格对外包距离下界", "当前格对下界记录值"],
    ["upper_witness_m", "当前材料点见证上界", "材料点见证记录值"],
  ]) {
    const value = event[key];
    if (typeof value !== "number" || !Number.isFinite(value) || value < 0) continue;
    const n = Number(value.toPrecision(6));
    metrics.push(event.distance_unit === "m" ? label + " " + n + " m" : legacy + " " + n + "（旧事件单位未注明）");
  }
  if (event.upper_witness_m === null) metrics.push("材料见证上界待定");
  for (const [key, label] of [["pair_tests", "累计已检查"], ["pruned_pairs", "累计已剪枝"], ["pending_pairs", "待处理"]]) {
    const n = event[key];
    if (typeof n === "number" && Number.isSafeInteger(n) && n >= 0) metrics.push(label + " " + n.toLocaleString("zh-CN") + " 对");
  }
  return metrics.join(" · ");
}
