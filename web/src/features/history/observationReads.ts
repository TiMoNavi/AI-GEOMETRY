import type { RecordedCall } from "./RecentCallHistory";

type FaceRange = [number, number];

/** Compare returned ranges only within the same immutable component and AI run. */
export function observationReads(calls: readonly RecordedCall[]) {
  const byComponent = new Map<string, FaceRange[]>();
  const byCall = new Map<number, {title: string; detail: string; group: string}>();
  for (const call of calls) {
    if (call.status !== "ok" || !call.trace_id) continue;
    const receipt = call.visualization;
    const asset = receipt?.asset_geometry;
    if (!asset?.asset_ref || !asset.part_id) continue;
    const result = call.result as {component_semantics?: string; observed_component_count?: number} | null;
    const group = JSON.stringify([call.trace_id, asset.asset_ref, asset.part_id]);
    if (result?.component_semantics !== "topological_surface_connectivity_only") continue;
    if (!asset.component_id && Number.isInteger(result.observed_component_count)) {
      byCall.set(call.id, {title: "列出连通分量", detail: `共享顶点分组 · 观察到 ${result.observed_component_count} 个分量`, group});
      continue;
    }
    const page = asset.page;
    if (!asset.component_id || !page) continue;
    const key = JSON.stringify([group, asset.component_id, page.total]);
    const ranges = byComponent.get(key) ?? [];
    const start = page.offset, end = start + page.count;
    const overlap = ranges.reduce((sum, [a, b]) => sum + Math.max(0, Math.min(end, b) - Math.max(start, a)), 0);
    const title = page.count > 0 && overlap === page.count ? "复读分量面页" : "读取分量面页";
    const range = page.count ? `第 ${start + 1}–${end} 面 / 共 ${page.total} 面` : "本页为空";
    const detail = [asset.component_id, range, overlap ? `${overlap} 面在此前回执已返回` : ""].filter(Boolean).join(" · ");
    byCall.set(call.id, {title, detail, group});
    if (!page.count || overlap === page.count) continue;
    let lo = start, hi = end;
    const remaining: FaceRange[] = [];
    for (const [a, b] of ranges) {
      if (b < start || end < a) remaining.push([a, b]);
      else { lo = Math.min(lo, a); hi = Math.max(hi, b); }
    }
    remaining.push([lo, hi]);
    byComponent.set(key, remaining);
  }
  return byCall;
}
