import { worldPoint } from "../../geometry/pose";
import { decodeMorton, type Vec3 } from "../../model/replay";
import type { TraversalEvent, TraversalTrace, VisualizationReceipt, VisualizationTarget } from "../../model/visualization";
import { dimension } from "./spatialReview";
import { explainTraversal, occupancy, projectionOutcome, traversalCellLocation } from "./traversalExplanation";

function eventTarget(trace: TraversalTrace, address: Pick<TraversalEvent, "depth" | "morton">): VisualizationTarget[] {
  const {depth, morton} = address;
  if (depth == null || !Number.isInteger(depth) || depth < 0 || depth > 17 ||
      morton == null || !Number.isSafeInteger(morton) || morton < 0 || morton >= 8 ** depth) return [];
  const {origin_m: origin, root_size_m: size} = trace.tree;
  const width = size / 2 ** depth;
  const indices = decodeMorton(morton, depth);
  const endpoint = (end: number) => indices.map((component, axis) => origin[axis] + (component + end) * width) as Vec3;
  return [{entity_id: trace.entity_id, part_id: trace.part_id, depth, morton, role: "subject",
    ...(trace.translation_m && trace.rotation_axes && {world_pose: {translation: trace.translation_m, axes: trace.rotation_axes}}),
    local_bounds_m: {min: endpoint(0), max: endpoint(1)}}];
}

function passageEvidence(trace: TraversalTrace, event: TraversalEvent, current?: VisualizationTarget) {
  if (!trace.passage) return;
  const region = eventTarget(trace, trace.passage.region)[0];
  const bounds = region?.local_bounds_m;
  const pose = region?.world_pose;
  if (!bounds || !pose) return;
  const normal = "xyz".indexOf(trace.passage.axis);
  const u = (normal + 1) % 3, v = (normal + 2) % 3;
  const polygons = [bounds.min[normal], bounds.max[normal]].map(end =>
    [[0, 0], [1, 0], [1, 1], [0, 1]].map(([i, j]) => {
      const p: Vec3 = [...bounds.min];
      p[normal] = end;
      p[u] = i ? bounds.max[u] : bounds.min[u];
      p[v] = j ? bounds.max[v] : bounds.min[v];
      return worldPoint(pose, p);
    }));
  const segments: [Vec3, Vec3][] = [];
  const previous = event.previous_cell && eventTarget(trace, event.previous_cell)[0]?.local_bounds_m;
  const next = current?.local_bounds_m;
  if (previous && next) {
    // Each half of this polyline stays inside its own cube, including coarse/fine neighbors.
    const midpoint = (a: number, b: number) => (a + b) / 2;
    const center = (b: typeof previous) => b.min.map((lo, i) => midpoint(lo, b.max[i])) as Vec3;
    const face = next.min.map((lo, i) => midpoint(Math.max(lo, previous.min[i]),
      Math.min(next.max[i], previous.max[i]))) as Vec3;
    const crossing = worldPoint(pose, face);
    segments.push([worldPoint(pose, center(previous)), crossing], [crossing, worldPoint(pose, center(next))]);
  }
  return {polygons, segments};
}

export function traversalFrame(receipt: VisualizationReceipt, trace: TraversalTrace, event: TraversalEvent,
  index: number, callId: number): VisualizationReceipt {
  const targets = eventTarget(trace, event);
  return {...receipt, cells: undefined, motion: undefined, region_m: undefined,
    targets, evidence: passageEvidence(trace, event, targets[0]),
    result_summary: undefined, evidence_summary: undefined,
    traversal_event: {call_id: callId, index, action: event.action, reason: event.reason}};
}

export function TraversalDetails({trace, event, index, action, reason}: {
  trace: TraversalTrace; event: TraversalEvent; index: number; action: string; reason?: string;
}) {
  const atom = trace.atoms?.find(item => item.start <= index && index < item.start + item.count);
  const volumes = [["本格贡献", event.volume_delta_m3], ["已累计各格的小计", event.volume_total_m3]] as const;
  const explanation = explainTraversal(trace, event) ?? reason;
  const location = traversalCellLocation(trace, event);
  return <>
    <p aria-label="当前计算"><strong>{action}{event.state && " · " + (occupancy[event.state] ?? event.state)}</strong>
      {explanation && "　" + explanation}</p>
    {location && <small aria-label="当前高亮格位置">{location}</small>}
    <small>{event.depth != null && event.morton != null && <>八叉树地址 D{event.depth} / Morton {event.morton}</>}
      {atom && <> · {atom.label} · 原子步骤 {index - atom.start + 1} / {atom.count}</>}</small>
    {(event.volume_delta_m3 || event.volume_total_m3) && <>
      <p aria-label="本格与小计">{volumes.map(([label, interval]) => interval &&
        label + "约 [" + interval.map(dimension).join(", ") + "] m³").filter(Boolean).join(" · ")}</p>
      <details><summary>查看原始体积区间</summary><dl aria-label="事件体积证据">{volumes.map(([label, interval]) => interval &&
        <div key={label}><dt>{label}</dt><dd>[{interval[0]}, {interval[1]}] m³</dd></div>)}</dl></details>
    </>}
  </>;
}

export function TraversalResult({trace, result, stopReason}: {trace: TraversalTrace; result?: unknown; stopReason?: string}) {
  const projection = projectionOutcome(result);
  return <>
    {projection && <details><summary>投影面积与方向支撑 · 最终回执</summary><p>{projection}</p></details>}
    {trace.passage && <p data-passage-status={trace.passage.status}>最终回执 · <strong>{{
      through: "确认贯通", blocked: "确认阻断", unresolved: "贯通未决"}[trace.passage.status]}</strong> · {stopReason}</p>}
    <small>{[trace.visited_nodes != null && "共访问 " + trace.visited_nodes + " 格",
      trace.selected_count != null && "共选中 " + trace.selected_count + " 格",
      !trace.traversal_complete && "遍历未完成", !trace.capture_complete && "仅保留部分事件"].filter(Boolean).join(" · ")}</small>
  </>;
}
