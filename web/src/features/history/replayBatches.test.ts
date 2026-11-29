import assert from "node:assert/strict";
import test from "node:test";
import type { HistoryItem } from "./HistoryPlayback";
import { buildReplayBatches } from "./replayBatches.ts";

const tools = new Map(["query_entity_relation", "other_read", "edit"].map(name =>
  [name, {annotations: {readOnlyHint: name !== "edit"}}] as const));
const snapshot = {branch: "main", step: 2, world_version: 2};

function operation(id: number, part: string, result: Record<string, unknown>, summary?: string): HistoryItem {
  return {...snapshot, call: {
    id, tool: "query_entity_relation", status: "ok", source: "mcp", trace_id: "chair-check",
    started_at: "", source_message: null, args: {}, result, error: null,
    visualization: {schema_version: 1, kind: "operation", outcome: "completed", snapshot,
      targets: ["C040", part].map(part_id => ({entity_id: "room", part_id, role: "surface"})),
      result_summary: summary},
  }};
}

test("interleaved topology and distance checks get one stop with counts, targets and original positions", () => {
  const contact = operation(174, "C001", {solid_relation: "touching", boundary_complete: true, boundary_relation: "area"},
    "实体关系 接触 · 边界关系 面 · 实体内部未重叠");
  contact.call!.visualization!.kind = "geometry_evidence";
  const separation = (id: number, part: string) => operation(id, part, {solid_relation: "disjoint"}, "实体关系 分离");
  const distance = (id: number, part: string, bounds: [number, number | null], exact: boolean, summary: string) =>
    operation(id, part, {distance_interval_m: bounds, distance_exact: exact}, summary);
  const items = [contact, distance(175, "C001", [0, 0], true, "距离 0 m"), separation(176, "C002"),
    distance(177, "C002", [.47, .47], true, "距离 0.47 m"), separation(181, "C003"), separation(184, "C004"),
    distance(186, "C003", [2.01, 2.13], false, "距离区间 [2.01, 2.13] m"), separation(191, "C011"),
    distance(192, "C004", [3.76, null], false, "距离下界 3.76 m，上界未定"),
    distance(196, "C011", [.46997, .46997], true, "距离 0.46997 m")];
  const byIndex = buildReplayBatches(items, tools);
  const batch = byIndex.get(9)!;
  assert.equal(byIndex.size, 10);
  assert.equal(batch, byIndex.get(3));
  assert.deepEqual([batch.start, batch.end, batch.representative], [0, 9, 0]);
  assert.match(batch.summary, /C040 ↔ C001 面接触/);
  assert.match(batch.summary, /面接触 · 4 次分离 · 3 次得到精确距离/);
  assert.match(batch.summary, /3 次得到精确距离/);
  assert.match(batch.summary, /C040 ↔ C004 仅得距离下界/);
  assert.deepEqual(batch.rows.map(row => items[row.index].call!.id), [174, 175, 176, 177, 181, 184, 186, 191, 192, 196]);
  assert.equal(batch.rows[8].result, "距离下界 3.76 m，上界未定");
});

test("short overviews keep incomplete results visible while preserving full detail text", () => {
  const longResult = "记录中的测量范围".repeat(20);
  const longTarget = "底部模型".repeat(20);
  const rows = [operation(0, longTarget, {}, longResult), ...Array.from({length: 5}, (_, i) =>
    operation(i + 1, "target" + i, {}, "类别" + i)), operation(6, "partial", {distance_interval_m: [2, null]})];
  rows[0].call!.visualization!.outcome = "clear";
  const batch = buildReplayBatches(rows, tools).get(0)!;
  assert.match(batch.summary, /仅得距离下界/);
  assert.match(batch.summary, /另有 2 种结果，见调用明细/);
  assert.doesNotMatch(batch.summary, /无干涉/);
  assert.ok(!batch.summary.includes(longResult) && !batch.summary.includes(longTarget));
  assert.equal(batch.rows[0].result, longResult);
  assert.ok(batch.rows[0].targets.includes(longTarget));
});

test("a page restart, gap or change of asset starts a new scan even for identical read calls", () => {
  function page(offset: number, asset_ref = "stored-asset"): HistoryItem {
    const row = operation(offset, "panel", {});
    row.call!.visualization!.asset_geometry = {asset_ref, part_id: "panel", component_id: "panel:0",
      bounds: [], triangles: [], page: {offset, count: Math.min(256, 1278 - offset), total: 1278}};
    return row;
  }
  const items = [0, 256, 512, 768, 1024, 0, 256, 768, 1024].map(n => page(n));
  items.push(page(0, "other-asset"), page(256, "other-asset"));
  const groups = buildReplayBatches(items, tools);
  assert.deepEqual(groups.get(0)?.samplePages, [0, 2, 4]);
  assert.equal(groups.get(0)?.summary, "panel · 连续读取 5 页 · 第 1–1278 个面，共 1278 个");
  assert.deepEqual(groups.get(5)?.samplePages, [5, 6]);
  assert.deepEqual(groups.get(7)?.samplePages, [7, 8]);
  assert.deepEqual(groups.get(10)?.samplePages, [9, 10]);
});

test("edits, notes, failed or running calls, unknown tools, missing or different snapshots, trace and source break a batch", () => {
  const makeRead = () => operation(1, "part", {}, "读取完成");
  const breaks: ((item: HistoryItem) => void)[] = [
    i => {i.edit = {tool: "edit"} as HistoryItem["edit"];},
    i => {i.agentEvent = {role: "assistant", content: "阶段说明", event_type: "progress", created_at: 1};},
    i => {i.call!.status = "failed";}, i => {i.call!.status = "running";},
    i => {i.call!.tool = "edit";}, i => {i.call!.tool = "unknown";}, i => {i.call!.tool = "other_read";},
    i => {i.call!.trace_id = null;}, i => {i.call!.trace_id = "next-trace";}, i => {i.call!.source = "http";},
    i => {i.call!.visualization!.snapshot = null;}, i => {i.step++;},
    i => {i.call!.visualization!.snapshot = {...snapshot, world_version: 3};},
  ];
  for (const interrupt of breaks) {
    const boundary = makeRead();
    interrupt(boundary);
    const groups = buildReplayBatches([makeRead(), makeRead(), boundary, makeRead(), makeRead()], tools);
    assert.equal(groups.size, 4);
    assert.deepEqual(groups.get(0)?.rows.map(row => row.index), [0, 1]);
    assert.deepEqual(groups.get(3)?.rows.map(row => row.index), [3, 4]);
    assert.equal(groups.has(2), false);
  }
  const eventCall = makeRead();
  assert.equal(buildReplayBatches([eventCall], tools).size, 0);
  eventCall.call!.progress_event_count = 15000;
  assert.equal(buildReplayBatches([makeRead(), eventCall, makeRead()], tools).size, 0);
  const decision = makeRead();
  decision.call!.visualization!.decision = {kind: "actions", candidates: [{id: "observe"}], selected_ids: ["observe"]};
  assert.equal(buildReplayBatches([makeRead(), decision, makeRead()], tools).size, 0);
});
