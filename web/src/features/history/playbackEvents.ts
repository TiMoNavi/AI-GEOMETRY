import type { TraversalEvent, TraversalTrace } from "../../model/visualization";

export const pageSize = 128;
export const sampleThreshold = 32;
export const flashFramesPerSecond = 3;
export const flashFrameMs = 1000 / flashFramesPerSecond;
export type PlaybackEvent = TraversalEvent & Record<string, unknown>;
export interface EventPage {offset: number; total: number; events: PlaybackEvent[]}

export function eventPageCovers(page: EventPage, total: number): boolean {
  return page.events.length >= Math.min(pageSize, Math.max(0, total - page.offset));
}

export function readEventPage(raw: unknown, offset: number, minimum: number, growing: boolean): EventPage {
  const page = raw as Partial<EventPage> | null;
  if (!page || page.offset !== offset || typeof page.total !== "number" || !Number.isSafeInteger(page.total) ||
      page.total < minimum || (!growing && page.total !== minimum) || !Array.isArray(page.events) ||
      page.events.length !== Math.min(pageSize, Math.max(0, page.total - offset)) ||
      !page.events.every(event => typeof event?.action === "string")) {
    throw new Error("事件分页与调用回执不一致");
  }
  return {offset, total: page.total, events: page.events};
}

const keyframeLabels: Record<string, string> = {
  expand: "首次展开子格", clip: "首次裁剪选区", descend: "首次下钻", deepest: "首次到达记录中的最深格",
  search: "开始搜索", measure: "首次测量", select: "首次选中", prune: "首次剪枝", reject: "首次排除候选",
  defer: "首次留待续查", path: "开始核对路径", witness: "首次取得几何见证",
  improved_witness: "收紧至记录中的最小见证上界", bulk_prune: "单次剪枝数量最多", stop: "记录的停止事件",
};

export function recordedKeyframes(count: number, positions?: Record<string, number>) {
  return Object.entries(positions ?? {}).filter(([kind, index]) =>
    Object.hasOwn(keyframeLabels, kind) && Number.isSafeInteger(index) && index >= 0 && index < count
  ).map(([kind, index]) => ({index, label: keyframeLabels[kind]}));
}

export function samplePositions(count: number, atoms: TraversalTrace["atoms"] = [],
  keyframes: ReturnType<typeof recordedKeyframes> = []): number[] {
  if (!count) return [];
  const samples = new Set([0, count - 1, ...keyframes.map(frame => frame.index)]);
  // Older journals lack an event index. Retain their evenly distributed samples.
  if (!keyframes.length) {
    for (let i = 0; i < 12; i++) samples.add(Math.round(i * (count - 1) / 11));
  }
  for (const atom of atoms) {
    if (!Number.isInteger(atom.start) || atom.start < 0 || atom.start >= count || !Number.isInteger(atom.count) || atom.count <= 0) continue;
    samples.add(atom.start);
    samples.add(Math.min(count - 1, atom.start + atom.count - 1));
  }
  const ordered = [...samples].sort((a, b) => a - b);
  // Fill remaining slots in the longest stretches between recorded decisions.
  while (ordered.length < Math.min(12, count)) {
    let end = 1;
    for (let i = 2; i < ordered.length; i++) {
      if (ordered[i] - ordered[i - 1] > ordered[end] - ordered[end - 1]) end = i;
    }
    ordered.splice(end, 0, Math.floor((ordered[end - 1] + ordered[end]) / 2));
  }
  return ordered;
}

/** A running call at the last published page waits. The same page finishes once sealed. */
export function playbackAdvance(index: number, count: number, running: boolean, samples?: number[]) {
  if (index + 1 >= count) return running ? "wait" : "finish";
  return samples?.find(next => next > index) ?? index + 1;
}

/**
 * Warm the page containing the next recorded sample, followed by the adjacent
 * page for sequential playback and manual navigation.
 */
export function playbackPrefetchOffsets(currentOffset: number, next: number | "wait" | "finish", count: number): number[] {
  const offsets = new Set<number>();
  if (typeof next === "number") {
    const target = Math.floor(next / pageSize) * pageSize;
    if (target !== currentOffset && target < count) offsets.add(target);
  }
  if (currentOffset + pageSize < count) offsets.add(currentOffset + pageSize);
  return [...offsets].sort((a, b) => a - b);
}
