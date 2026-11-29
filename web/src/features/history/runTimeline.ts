import type { Summary } from "../../api/session";
import type { RecordedCall } from "./RecentCallHistory";
import type { HistoryItem, HistoryRun } from "./HistoryPlayback";
import { mergeReplayTimeline, type ReplayAgentEvent, type ReplayPosition } from "./replayTimeline.ts";

export function recordedEdit(call: RecordedCall): Summary | undefined {
  const edit = (call.result as { step?: Summary } | null)?.step;
  return edit && call.call_id && edit.tool === call.tool && edit.call_id === call.call_id ? edit : undefined;
}

export function operationItem(call: RecordedCall | undefined, fallback: ReplayPosition, edit?: Summary): HistoryItem {
  const snapshot = call?.visualization?.snapshot;
  const cursor = call?.after ?? call?.before;
  const position = snapshot ?? (cursor ? {branch: cursor.branch, step: cursor.head} : fallback);
  const started = call ? Date.parse(call.started_at) : NaN;
  return {id: call ? `call-${call.id}` : `step-${fallback.branch}-${fallback.step}`,
    kind: "operation", timestamp: Number.isFinite(started) ? started : fallback.step,
    branch: position.branch, step: position.step, call, edit: edit ?? (call && recordedEdit(call))};
}

export function timelineItems(items: HistoryItem[], events: ReplayAgentEvent[], origin: ReplayPosition, traceScope?: string) {
  const operations = items.map(item => ({
    id: item.id!, timestamp: item.timestamp!, traceId: item.call?.trace_id, value: item,
    position: {branch: item.branch, step: item.step},
    before: item.call?.before && {branch: item.call.before.branch, step: item.call.before.head},
  }));
  return mergeReplayTimeline(operations, events, origin, traceScope).map((entry): HistoryItem =>
    entry.kind === "operation" ? entry.value : {id: entry.id, kind: "agent", timestamp: entry.timestamp,
      branch: entry.position.branch, step: entry.position.step, agentEvent: entry.event});
}

export function updateRunTimeline(run: HistoryRun, calls: RecordedCall[], notes?: ReplayAgentEvent[]): HistoryRun {
  const operations = new Map(run.items.filter(item => !item.agentEvent).map(item => [item.id, item]));
  const stepsWithoutReceipt = new Map([...operations.values()].filter(item => !item.call && item.edit?.call_id)
    .map(item => [item.edit!.call_id, item]));
  let activeId = run.items[run.index].id;
  let changed = false;
  for (const call of calls) {
    const id = `call-${call.id}`;
    const existing = operations.get(id);
    if (existing?.call === call) continue;
    const edit = recordedEdit(call);
    const receipt = !call.stages?.some(stage => stage.name === "receipt");
    const stepItem = receipt && edit ? stepsWithoutReceipt.get(edit.call_id) : undefined;
    if (!existing && !stepItem) {
      if (!call.trace_id || !run.scope.traceIds.includes(call.trace_id)) continue;
      if (!run.traceScope) {
        const snapshot = call.visualization?.snapshot ?? (edit && call.after && {branch: call.after.branch, step: call.after.head});
        if (!receipt || !snapshot || snapshot.branch !== run.scope.branch || snapshot.step < run.scope.step) continue;
      }
    }
    if (stepItem) {
      operations.delete(stepItem.id);
      stepsWithoutReceipt.delete(edit?.call_id);
      if (activeId === stepItem.id) activeId = id;
    }
    operations.set(id, operationItem(call, existing ?? stepItem ?? run.scope, existing?.edit ?? stepItem?.edit ?? edit));
    changed = true;
  }
  if (!changed && !notes) return run;
  const events = notes ?? run.items.flatMap(item => item.agentEvent ? [item.agentEvent] : []);
  const items = timelineItems([...operations.values()], events, run.scope, run.traceScope);
  const index = items.findIndex(item => item.id === activeId);
  if (index < 0) return run;
  const advance = run.followLive && run.finished && index + 1 < items.length;
  return {...run, items, index: advance ? index + 1 : index,
    finished: advance ? false : run.finished, playing: advance || run.playing};
}
