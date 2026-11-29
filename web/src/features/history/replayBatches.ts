import type { HistoryItem } from "./HistoryPlayback";
import type { RecordedCall } from "./RecentCallHistory";
import { callNarrative } from "./callNarrative.ts";
import { callTargetLabel, fields } from "./spatialReview.ts";

export interface ReplayBatch {
  start: number;
  /** Inclusive index into the original timeline. */
  end: number;
  representative: number;
  /** An ordered scan shows its real pages at the beginning, middle and end. */
  samplePages?: number[];
  rows: {index: number; targets: string; result: string}[];
  summary: string;
}

type ToolCatalog = ReadonlyMap<string, {annotations: {readOnlyHint: boolean}}>;

function batchKey(item: HistoryItem, tools: ToolCatalog): string | undefined {
  const call = item.call;
  const snapshot = call?.visualization?.snapshot;
  if (item.edit || item.agentEvent || !call?.trace_id || call.status !== "ok" || !snapshot ||
      snapshot.branch !== item.branch || snapshot.step !== item.step || !tools.get(call.tool)?.annotations.readOnlyHint) return;
  // These calls have their own recorded steps or choices. The representative
  // of a group cannot reproduce another call's traversal or selected region.
  if (call.visualization?.decision || call.visualization?.operation_trace ||
      call.visualization?.recursion || (call.progress_event_count ?? 0) > 0) return;
  const asset = call.visualization?.asset_geometry;
  return JSON.stringify([call.trace_id, call.source, call.tool, snapshot.branch, snapshot.step, snapshot.world_version,
    asset?.asset_ref, asset?.part_id, asset?.component_id, !!asset?.page, asset?.page?.total]);
}

const relationLabels: Record<string, string> = {
  disjoint: "分离", touching: "接触", overlap: "重叠", equal: "重合",
  a_within_b: "A 在 B 内", b_within_a: "B 在 A 内", undetermined: "实体关系未决",
};
const contactDimensions: Record<string, string> = {point: "点接触", line: "线接触", area: "面接触"};
const outcomeLabels: Record<string, string> = {
  contact: "接触", overlap: "重叠", unresolved: "结果未决", unavailable: "回执信息不全",
};
interface Category {family: "relation" | "distance" | "other"; label: string; incomplete: boolean}

/** Describe recorded fields. A zero surface distance alone cannot establish a solid relation. */
function category(call: RecordedCall, conclusion: string): Category {
  const result = fields(call.result);
  if (typeof result.solid_relation === "string") {
    const relation = result.solid_relation;
    let label = relationLabels[relation] ?? relation;
    if (relation === "touching" && result.boundary_complete === true)
      label = contactDimensions[String(result.boundary_relation)] ?? label;
    if (result.boundary_complete === false) label += "（边界未决）";
    return {family: "relation", label, incomplete: relation === "undetermined" || result.boundary_complete === false};
  }
  if (Array.isArray(result.distance_interval_m)) {
    const [lower, upper] = result.distance_interval_m;
    if (typeof lower === "number" && typeof upper === "number")
      return {family: "distance", label: result.distance_exact === true ? "得到精确距离" : "得到距离区间",
        incomplete: result.distance_exact !== true};
    return {family: "distance", label: typeof lower === "number" && upper === null ? "仅得距离下界" : "距离未决",
      incomplete: true};
  }
  const outcome = call.visualization!.outcome;
  return {family: "other", label: outcomeLabels[outcome] ?? (conclusion || "未记录结果摘要"),
    incomplete: outcome === "unresolved" || outcome === "unavailable" || result.complete === false};
}

function shortText(text: string, limit: number) {
  const line = text.replace(/\s+/gu, " ").trim();
  return line.length <= limit ? line : Array.from(line).slice(0, limit - 1).join("") + "…";
}

function makeBatch(items: readonly HistoryItem[], start: number, end: number): ReplayBatch {
  const rows: ReplayBatch["rows"] = [];
  const groups = new Map<string, Category & {count: number; targets: string; first: number}>();
  let representative = start, bestScore = -1;
  for (let index = start; index <= end; index++) {
    const call = items[index].call!;
    const receipt = call.visualization!;
    const {conclusion} = callNarrative(call, call.title ?? call.tool);
    const verdict = category(call, conclusion);
    const targets = callTargetLabel(call);
    rows.push({index, targets: targets || call.source_message || `调用 #${call.id}`, result: conclusion || verdict.label});
    const key = JSON.stringify([verdict.family, verdict.label]);
    const group = groups.get(key);
    if (group) {
      group.count++;
      group.incomplete ||= verdict.incomplete;
    } else groups.set(key, {...verdict, count: 1, targets, first: index});

    // Prefer a recorded witness to a generic object highlight for the overview.
    const evidence = receipt.evidence;
    const hasWitness = !!(evidence?.points?.length || evidence?.segments?.length || evidence?.polygons?.length);
    const result = fields(call.result);
    const contact = result.solid_relation === "touching" || result.interiors_overlap === true ||
      receipt.outcome === "contact" || receipt.outcome === "overlap";
    const score = Number(hasWitness) * 2 + Number(contact);
    if (score > bestScore) {bestScore = score; representative = index;}
  }
  const asset = items[start].call?.visualization?.asset_geometry;
  const lastPage = items[end].call?.visualization?.asset_geometry?.page;
  if (asset?.page && lastPage) {
    const samplePages = [...new Set([start, Math.floor((start + end) / 2), end])];
    const lastFace = lastPage.offset + lastPage.count;
    const subject = asset.part_id ?? asset.component_id;
    const summary = (subject ? subject + " · " : "") +
      `连续读取 ${end - start + 1} 页 · 第 ${asset.page.offset + 1}–${lastFace} 个面，共 ${asset.page.total} 个`;
    return {start, end, representative: start, rows, summary, samplePages};
  }
  const familyOrder = {relation: 0, distance: 1, other: 2};
  const shown = [...groups.values()].sort((a, b) => Number(b.incomplete) - Number(a.incomplete)).slice(0, 5);
  shown.sort((a, b) => familyOrder[a.family] - familyOrder[b.family] || a.first - b.first);
  const labels = shown.map(({label, count, targets}) => {
    const subject = count === 1 && targets ? shortText(targets, 28) + " " : count + " 次";
    return subject + shortText(label, 36);
  });
  if (groups.size > labels.length) labels.push(`另有 ${groups.size - labels.length} 种结果，见调用明细`);
  return {start, end, representative, rows, summary: labels.join(" · ")};
}

/** The projection indexes the original operations, so a detail link keeps its exact position. */
export function buildReplayBatches(items: readonly HistoryItem[], tools: ToolCatalog): Map<number, ReplayBatch> {
  const byIndex = new Map<number, ReplayBatch>();
  let start = 0;
  let previousKey: string | undefined;
  for (let index = 0; index <= items.length; index++) {
    const key = index < items.length ? batchKey(items[index], tools) : undefined;
    const page = items[index]?.call?.visualization?.asset_geometry?.page;
    const prior = items[index - 1]?.call?.visualization?.asset_geometry?.page;
    if (key === previousKey && (!key || !page || (prior && prior.count > 0 && page.count > 0 &&
      page.offset === prior.offset + prior.count))) continue;
    if (previousKey && index - start >= 2) {
      const batch = makeBatch(items, start, index - 1);
      for (let member = start; member < index; member++) byIndex.set(member, batch);
    }
    previousKey = key;
    start = index;
  }
  return byIndex;
}
