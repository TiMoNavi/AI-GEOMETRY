import type { TraversalEvent, TraversalTrace } from "../../model/visualization";

export const pageSize = 128;
export const sampleThreshold = 32;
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

/** Keep every nonempty algorithm phase's endpoints, plus twelve distributed recorded examples. */
export function samplePositions(count: number, atoms: TraversalTrace["atoms"] = []): number[] {
  if (!count) return [];
  const samples = new Set<number>();
  for (let i = 0; i < 12; i++) samples.add(Math.round(i * (count - 1) / 11));
  for (const atom of atoms) {
    if (!Number.isInteger(atom.start) || atom.start < 0 || atom.start >= count || !Number.isInteger(atom.count) || atom.count <= 0) continue;
    samples.add(atom.start);
    samples.add(Math.min(count - 1, atom.start + atom.count - 1));
  }
  return [...samples].sort((a, b) => a - b);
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
