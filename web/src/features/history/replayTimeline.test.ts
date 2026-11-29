import assert from "node:assert/strict";
import test from "node:test";
import type { HistoryRun } from "./HistoryPlayback";
import type { RecordedCall } from "./RecentCallHistory";
import { operationItem, updateRunTimeline } from "./runTimeline.ts";
import { mergeReplayTimeline, operationEventVisualization, parseReplayOperation,
  type ReplayAgentEvent, type ReplayOperation } from "./replayTimeline.ts";

const position = {branch: "main", step: 4};

function journalCall(id: number, trace = "turn", branch = "main", step = 4): RecordedCall {
  return {id, tool: "inspect", status: "ok", trace_id: trace, started_at: new Date(id * 1000).toISOString(),
    args: {}, result: {}, error: null, source: "mcp", source_message: null,
    visualization: {kind: "geometry_evidence", schema_version: 1, outcome: "completed",
      targets: [], snapshot: {branch, step, world_version: 1}}};
}

function liveRun(call: RecordedCall): HistoryRun {
  return {items: [operationItem(call, position)], index: 0, playing: true, finished: false, replay: 1,
    followLive: true, liveAvailable: true, traceScope: "turn", scope: {...position, traceIds: ["turn"]}};
}

test("a live replay keeps the selected call across journal and commentary updates in either order", () => {
  const initial = journalCall(2);
  const run = liveRun({...initial, status: "running"});
  const nextCall = journalCall(3);
  const journal = [initial, nextCall, nextCall, journalCall(4, "another")];
  const notes: ReplayAgentEvent[] = [{id: 7, role: "assistant", event_type: "progress", created_at: 1,
    trace_id: "turn", content: "检查进度"}];
  for (const updated of [updateRunTimeline(updateRunTimeline(run, journal), [], notes),
    updateRunTimeline(updateRunTimeline(run, [], notes), journal)]) {
    assert.deepEqual(updated.items.map(item => item.id), ["note-7", "call-2", "call-3"]);
    assert.equal(updated.items[updated.index].call, initial);
    assert.equal(updateRunTimeline(updated, journal), updated);
  }
});

test("live branch playback respects the snapshot window and resumes only after the last played item", () => {
  const run = {...liveRun(journalCall(2)), traceScope: undefined, playing: false, finished: true};
  const earlier = updateRunTimeline(run, [journalCall(1), journalCall(3, "turn", "other"),
    journalCall(4, "turn", "main", 3)]);
  assert.deepEqual(earlier.items.map(item => item.id), ["call-1", "call-2"]);
  assert.equal(earlier.index, 1);
  assert.equal(earlier.finished, true);
  const nextCall = journalCall(5);
  const resumed = updateRunTimeline(earlier, [nextCall]);
  assert.equal(resumed.items[resumed.index].call, nextCall);
  assert.equal(resumed.playing, true);
  const paused = updateRunTimeline({...earlier, followLive: false}, [nextCall]);
  assert.equal(paused.items[paused.index].id, "call-2");
  assert.equal(paused.playing, false);
});

test("merges AI messages and operation records by their recorded timestamps", () => {
  const operations: ReplayOperation<string>[] = [
    {id: "call-2", timestamp: 2_000, traceId: "turn-a", position, value: "second"},
    {id: "call-1", timestamp: 1_000, traceId: "turn-a", position, value: "first"},
  ];
  const events: ReplayAgentEvent[] = [
    {role: "assistant", event_type: "progress", content: "检查对象", trace_id: "turn-a", created_at: 1.5},
    {role: "user", event_type: "message", content: "题目", trace_id: "turn-a", created_at: 0.5},
    {role: "assistant", event_type: "activity", content: "冗余工具活动", trace_id: "turn-a", created_at: 1.7},
  ];

  const timeline = mergeReplayTimeline(operations, events, position);

  assert.deepEqual(timeline.map(item => item.id), [
    "agent-turn-a-0.5-1", "call-1", "agent-turn-a-1.5-0", "call-2",
  ]);
  assert.deepEqual(timeline[0].position, position);
  assert.deepEqual(timeline[2].position, position);
});

test("uses recorded result and evidence summaries while parsing common parameters", () => {
  const parsed = parseReplayOperation({
    id: 12,
    tool: "geometry-measure-cell-clearance",
    source_message: "测量椅子到墙的距离",
    args: {moving: [{entity_id: "chair", part_id: "seat"}], max_pairs: 2048, branch: "main"},
    result: {},
    status: "ok",
    started_at: "2026-11-28T00:00:00.000Z",
    visualization: {schema_version: 1, kind: "geometry_evidence", snapshot: null, outcome: "completed",
      targets: [], result_summary: "距离区间 [0.2, 0.3] m", evidence_summary: "比较椅子和墙的材料格。"},
  }, "材料格间距");

  assert.equal(parsed.intent, "测量椅子到墙的距离");
  assert.deepEqual(parsed.parameters, ["moving chair / seat", "max pairs 2048"]);
  assert.equal(parsed.conclusion, "距离区间 [0.2, 0.3] m");
  assert.equal(parsed.evidence, "比较椅子和墙的材料格。");
});

test("maps paired search events to the recorded spatial targets", () => {
  const receipt = {schema_version: 1 as const, kind: "geometry_evidence" as const, snapshot: position,
    outcome: "running" as const, targets: []};
  const event = {action: "measure", lower_bound_m: 0.25, targets: [
    {entity_id: "chair", part_id: "seat", role: "moving", depth: 2, morton: 5,
      tree: {origin_m: [0, 0, 0], root_size_m: 4},
      world_pose: {translation: [1, 0, 0], axes: [1, 2, 3]}},
    {entity_id: "wall", part_id: "panel", role: "obstacle", depth: 1, morton: 3,
      tree: {origin_m: [-2, 0, 0], root_size_m: 2},
      world_pose: {translation: [0, 0, 0], axes: [1, 2, 3]}},
  ]};

  const frame = operationEventVisualization(receipt, 19, event, 7);

  assert.equal(frame?.traversal_event?.action, "measure");
  assert.deepEqual(frame?.targets.map(target => [target.entity_id, target.role, target.depth, target.morton]), [
    ["chair", "moving", 2, 5], ["wall", "obstacle", 1, 3],
  ]);
  assert.deepEqual(frame?.targets[0].local_bounds_m, {min: [1, 0, 1], max: [2, 1, 2]});
});

test("renders only the current event evidence and clears targets for text-only events", () => {
  const receipt = {schema_version: 1 as const, kind: "geometry_evidence" as const, snapshot: position,
    outcome: "completed" as const, targets: [], result_summary: "final answer",
    evidence_summary: "final witness", evidence: {points: [[9, 9, 9] as [number, number, number]]}};
  const frame = operationEventVisualization(receipt, 20, {action: "measure", distance_unit: "m",
    lower_bound_m: 0.5, upper_witness_m: 1.25, pruned_pairs: 0, pending_pairs: 16, evidence: {points: [[0, 0, 0], [1, 0, 0]],
      segments: [[[0, 0, 0], [1, 0, 0]]]}}, 3);

  assert.deepEqual(frame.evidence?.points, [[0, 0, 0], [1, 0, 0]]);
  assert.deepEqual(frame.evidence?.segments, [[[0, 0, 0], [1, 0, 0]]]);
  assert.match(frame.result_summary ?? "", /0\.5 m/);
  assert.match(frame.result_summary ?? "", /累计已剪枝 0 对.*待处理 16 对/);
  assert.doesNotMatch(frame.result_summary ?? "", /final answer/);
  assert.doesNotMatch(frame.evidence_summary ?? "", /final witness/);

  const empty = operationEventVisualization(receipt, 20, {action: "stop", reason: "budget"}, 4);
  assert.deepEqual(empty.targets, []);
  assert.equal(empty.evidence, undefined);
  assert.equal(empty.result_summary, undefined);
});

test("associates phase notes inside an edit with the recorded pre-edit snapshot", () => {
  const operations: ReplayOperation<{status: string; before: typeof position; finished_at: string}>[] = [
    {id: "edit", timestamp: 1_000, traceId: "turn", position: {branch: "main", step: 5},
      before: position, value: {status: "ok", before: position, finished_at: "1970-01-01T00:00:03.000Z"}},
  ];
  const events: ReplayAgentEvent[] = [
    {role: "assistant", event_type: "progress", content: "正在修改", trace_id: "turn", created_at: 2},
    {role: "assistant", event_type: "message", content: "修改完成", trace_id: "turn", created_at: 4},
  ];

  const timeline = mergeReplayTimeline(operations, events, position);

  assert.deepEqual(timeline.filter(item => item.kind === "agent").map(item => item.position.step), [4, 5]);
});
