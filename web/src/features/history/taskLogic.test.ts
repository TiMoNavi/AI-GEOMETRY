import assert from "node:assert/strict";
import test from "node:test";
import type { RecordedCall } from "./RecentCallHistory";
import { taskLogic } from "./taskLogic.ts";
import { observationReads } from "./observationReads.ts";

const at = (second: number) => new Date(Date.UTC(2026, 0, 1, 0, 0, second)).toISOString();
function call(id: number, extra: Partial<RecordedCall> = {}): RecordedCall {
  return {id, trace_id: "run", source: "mcp", status: "ok", tool: "measure", args: {}, result: {},
    started_at: at(id * 2), finished_at: at(id * 2 + 1), error: null, source_message: null, ...extra};
}

test("reference edges require a completed producer in the trace and an exact recorded input", () => {
  const calls = [
    call(1, {result: {asset_ref: "a", continuation_ref: "p"}}),
    call(2, {args: {instances: [{asset_ref: "a"}], continuation_ref: "p"}, result: {asset_ref: "a", next_call: {continuation_ref: "template"}}}),
    call(3, {result: {asset_ref: "other"}, trace_id: "elsewhere"}),
    call(4, {status: "failed", result: {asset_ref: "failed"}}),
    call(5, {result: {asset_ref: "unfinished"}, finished_at: at(29)}),
    call(6, {result: {asset_ref: "a…"}}),
    call(7, {args: {list: ["other", "failed", "unfinished", "a…", "a"].map(asset_ref => ({asset_ref})), continuation_ref: "template"}}),
  ];
  assert.deepEqual(taskLogic(calls, "run").links.map(({from, to, kind}) => [from, to, kind]),
    [[1, 2, "资产引用"], [1, 2, "续查引用"], [1, 7, "资产引用"]]);
});

test("snapshot edges originate at the matching committed edit", () => {
  const after = {branch: "main", head: 1, world_version: 5};
  const result = {step: {call_id: "edit", tool: "edit", step: 1, status: "ok", version_after: 5}};
  const read = (branch: string, world_version: number) =>
    ({snapshot: {branch, step: 1, world_version}} as RecordedCall["visualization"]);
  const calls = [
    call(1, {call_id: "repeated-receipt", tool: "edit", result, after}),
    call(2, {call_id: "edit", tool: "edit", result, after}),
    call(3, {visualization: read("other", 5)}), call(4, {visualization: read("main", 6)}),
    call(5, {visualization: read("main", 5)}), call(6, {visualization: read("main", 5), status: "failed"}),
  ];
  assert.deepEqual(taskLogic(calls, "run").links.map(({from, to, kind}) => [from, to, kind]), [[2, 5, "场景快照"]]);
});

test("component page coverage belongs to a single asset and component, including overlapping rereads", () => {
  function page(id: number, offset: number, count: number, asset_ref = "a"): RecordedCall {
    const asset_geometry = {asset_ref, part_id: "surface", component_id: "c", bounds: [], triangles: [],
      page: {offset, count, total: 24}};
    return call(id, {result: {component_semantics: "topological_surface_connectivity_only"},
      visualization: {schema_version: 1, kind: "operation", outcome: "completed", snapshot: null, targets: [], asset_geometry}});
  }
  const reads = observationReads([page(1, 0, 6), page(2, 12, 6), page(3, 4, 10), page(4, 0, 18), page(5, 0, 18, "b")]);
  assert.match(reads.get(3)!.detail, /4 面在此前回执已返回/);
  assert.equal(reads.get(4)!.title, "复读分量面页");
  assert.equal(reads.get(5)!.title, "读取分量面页");
});

test("a recorded suggestion links only to its actual arguments on the same snapshot", () => {
  const snapshot = {branch: "main", step: 1, world_version: 1};
  const visualization = {snapshot, schema_version: 1, kind: "operation", outcome: "completed", targets: []} as const;
  const receipt = {...visualization, targets: []};
  const args = {entity_id: "chair", range_m: [0, 1]};
  const choose = call(1, {result: {followup: {next_call: {name: "survey", arguments: args}}},
    visualization: {...receipt, decision: {kind: "actions", candidates: [{id: "A"}], selected_ids: ["A"]}}});
  const inspect = (id: number, args: Record<string, unknown>) => call(id, {tool: "survey", args, visualization: receipt});
  const other = inspect(4, args);
  other.visualization = {...receipt, snapshot: {...snapshot, step: 2}};
  const links = taskLogic([choose, inspect(2, {range_m: [0, 1], entity_id: "chair"}), inspect(3, {...args, range_m: [1, 2]}), other], "run").links;
  assert.deepEqual(links.map(link => [link.from, link.to, link.kind]), [[1, 2, "建议调用匹配"]]);
});

test("follow-up selections match recorded observations from the same trace, asset, and snapshot", () => {
  const receipt = {snapshot: {branch: "main", step: 2, world_version: 3},
    schema_version: 1, kind: "operation", outcome: "completed", targets: []} as const;
  const visualization = {...receipt, targets: []};
  const selected = {entity_id: "e", part_id: "p", asset_ref: "a",
    regions: [{depth: 2, morton: 9}, {depth: 2, morton: 10}, {omitted_items: 2}]};
  const producer = call(1, {tool: "geometry-select-cells", visualization, result: {selection: selected}});
  function read(id: number, extra: Partial<RecordedCall> = {}) {
    return call(id, {visualization, args: {selection: selected}, ...extra});
  }
  const pending = {...producer, id: 2, finished_at: at(40)};
  const differentSnapshot = {...visualization, snapshot: {...receipt.snapshot, step: 3}};
  const links = taskLogic([producer, pending, read(3), read(4, {visualization: differentSnapshot}),
    read(5, {args: {selection: {...selected, asset_ref: "other"}}}), read(6, {trace_id: "other"}),
    read(7, {args: {selection: {...selected, regions: [{depth: 2, morton: 11}]}}})], "run").links;
  assert.deepEqual(links.filter(link => link.kind === "沿用观察格"),
    [{from: 1, to: 3, kind: "沿用观察格", evidence: "e/p · D2/M9、D2/M10"}]);
});

test("cell selection links use the saved addresses beyond the JSON preview", () => {
  const visualization = {snapshot: {branch: "main", step: 2, world_version: 3}, schema_version: 1,
    kind: "operation", outcome: "completed", targets: []} as const;
  const scope = {entity_id: "e", part_id: "p", asset_ref: "a"};
  const regions = Array.from({length: 6}, (_, morton) => ({depth: 2, morton}));
  const source = call(1, {tool: "geometry-select-cells", result: {selection: {...scope, regions}},
    visualization: {...visualization, targets: [], cell_selections: [{...scope, source: "result", path: "selection",
      total: 7, addresses: [...regions.map(c => [c.depth, c.morton, c.depth, c.morton] as
        [number, number, number, number]), [2, 10, 2, 10]]}]}});
  const follow = call(2, {args: {selection: {...scope, regions: [{omitted_items: 1}]}},
    visualization: {...visualization, targets: [], cell_selections: [{...scope, source: "request", path: "selection",
      total: 1, addresses: [[2, 10]]}]}});
  assert.deepEqual(taskLogic([source, follow], "run").links.filter(link => link.kind === "沿用观察格"),
    [{from: 1, to: 2, kind: "沿用观察格", evidence: "e/p · D2/M10"}]);
});
