import type { TraversalEvent, TraversalTrace } from "../../model/visualization";
import { dimension, fields } from "./spatialReview.ts";
import { decodeMorton } from "../../model/replay.ts";

export const occupancy: Record<string, string> = {
  solid: "实心", boundary: "边界", mixed: "混合", empty: "空", unknown: "未知", unread: "未读取",
};

/** Describe the highlighted octree cell in the part's local coordinate frame. */
export function traversalCellLocation(trace: TraversalTrace, event: TraversalEvent): string | undefined {
  const {depth, morton} = event;
  if (depth == null || !Number.isInteger(depth) || depth < 0 || depth > 17 ||
      morton == null || !Number.isSafeInteger(morton) || morton < 0 || morton >= 8 ** depth) return;

  const {origin_m: origin, root_size_m: rootSize} = trace.tree;
  const width = rootSize / 2 ** depth;
  const indices = decodeMorton(morton, depth);
  const ranges = indices.map((index, axis) => {
    const lower = origin[axis] + index * width;
    return `[${dimension(lower)}, ${dimension(lower + width)}]`;
  });
  return `当前高亮是输入部件的体素检查格，细分层级 ${depth}，边长 ${dimension(width)} m。部件局部范围为 X ${ranges[0]}、Y ${ranges[1]}、Z ${ranges[2]} m。`;
}

const explanations: Record<string, string> = {
  node_budget_reached: "本次访问格数已达上限，保留这个地址，供下次续查。",
  clip_to_requested_regions: "按输入地址裁出要检查的更小区域，沿用父格已有的证据。",
  axial_filter: "这个格在指定的轴向切层之外，跳过这一支。",
  local_box: "这个格在指定的局部范围之外，跳过这一支。",
  state_filter: "这个格的占据状态不符合筛选条件，将它从选区排除。",
  empty_zero: "这个格为空，材料体积上下界都增加 0。",
  inner_and_outer: "材料占满这个格，体积上下界各加一个整格的体积。",
  outer_only: "格内的材料体积未确定，下界加 0，上界加一个整格的体积。",
  unread_outer_only: "这个格留待续查，先将整格体积计入上界。",
  certain_empty_candidate: "从入口沿已知空格的公共面可以到达这里，继续检查能否到达另一端。",
  possible_void_candidate: "从入口到这里的路线经过待核实格，继续沿有公共面的相邻格查找出口。",
  certain_empty_path: "这条贯通路线全部经过已确认的空格。",
  possible_void_path: "这条候选路线经过待核实的格，需要补充这些格的证据。",
};

export function explainTraversal(trace: TraversalTrace, event: TraversalEvent): string | undefined {
  if (event.action === "expand" && event.reason === "stored_children" && event.depth != null) {
    const width = trace.tree.root_size_m / 2 ** event.depth;
    return `当前高亮框是父格的完整范围。这个格已保存子格且占据状态为混合，算法继续按八叉树细分，检查落入输入选区的子格；子格边长 ${dimension(width / 2)} m。`;
  }
  if (event.action === "expand" && event.reason === "clip_to_requested_regions") {
    if (event.state === "boundary") {
      return "输入选区比这份父格证据更细。父格只确认表面穿过该格，无法指出材料落在哪个子格，因此目标子格按未知处理。";
    }
    if (event.state === "solid" || event.state === "empty") {
      return `输入选区比这份父格证据更细，目标子格继承父格的${occupancy[event.state]}状态，再按选区地址继续处理。`;
    }
    return "按输入地址从父格中截取更小的目标区域，并沿用父格已有证据；父格证据不足时，目标区域保持待核实。";
  }
  if (event.action === "select" && event.reason === "accepted_state") {
    if (trace.operation === "geometry-measure-cells") {
      if (event.state === "empty") return "把空格也保留在测量选区。累计时，它对材料体积贡献 0。";
      if (event.state === "solid") return "保留整个实心格。累计时，它的体积同时计入材料的下界和上界。";
      return "保留这个格。格内的材料体积仍有不确定性，累计时只用它约束上界。";
    }
    if (trace.passage) return event.state === "solid" ? "记录这个实心格。后续空域路径搜索会排除它。"
      : event.state === "empty" ? "记录这个空格，供后续沿公共面查找通路。"
      : "这个格的可通行性待定，保留作候选通路检查。";
    return "这个格符合筛选条件，将它的地址加入输出选区。";
  }
  if (event.action === "search" && event.reason) {
    const candidate = event.reason === "certain_empty_candidate"
      ? "当前节点是已确认的空格。"
      : "当前节点属于可能的空域路线，至少有一格仍待核实。";
    return `从入口端面向出口端面扩展面邻接路线。${candidate}路线代价先比较待核实格数量，再比较跨越的公共面数量。`;
  }
  if (event.action === "path" && event.reason) {
    const move = event.previous_cell ? "最终路线从上一个格穿过公共面进入当前格。" : "最终路线从所选区域的入口端面开始。";
    if (event.reason === "certain_empty_path") return move + "这条路线上的格都已确认为空。";
    if (event.reason === "possible_void_path") return move + "这条候选路线至少经过一个待核实格，当前证据还不能确认空域贯通。";
    if (explanations[event.reason]) return move + explanations[event.reason];
    return move;
  }
  if (event.action === "defer" && event.reason === "node_budget_reached") {
    return "本次遍历预算用完，当前地址保留在待续查前沿；它未被读取，测量时仍按可能含有材料计入上界。";
  }
  if (event.action === "prune" && event.reason) {
    return explanations[event.reason];
  }
  if (event.action === "accumulate" && event.reason) {
    return explanations[event.reason];
  }
  return event.reason ? explanations[event.reason] : undefined;
}

/** These are the final measures in the saved receipt, independent of the playback cursor. */
export function projectionOutcome(result: unknown): string | undefined {
  const r = fields(result), projection = fields(r.projection);
  const {axis, uv_axes: uv, area_interval_m2: area} = projection;
  if (!["x", "y", "z"].includes(String(axis)) || !Array.isArray(uv) || uv.length !== 2 ||
      !uv.every(a => ["x", "y", "z"].includes(a)) || !Array.isArray(area) || area.length !== 2 ||
      !area.every(n => typeof n === "number" && Number.isFinite(n))) return;
  const plane = uv.join("").toUpperCase();
  const projectionText = `沿局部 ${String(axis).toUpperCase()} 轴向 ${plane} 平面投影，重叠处只计一次，面积约在 [${area.map(dimension).join(", ")}] m²。`;
  if (projection.bounds_center_uv_interval_m === null && r.support_intervals_m === null &&
      Array.isArray(r.volume_interval_m3) && r.volume_interval_m3[0] === 0) {
    return projectionText + "本次未找到实心格来约束各方向的极值，投影外接框中心和方向支撑仍未决。";
  }
  return projectionText;
}
