import assert from "node:assert/strict";
import test from "node:test";
import type { TraversalEvent, TraversalTrace } from "../../model/visualization.ts";
import { explainTraversal, traversalCellLocation } from "./traversalExplanation.ts";

const trace: TraversalTrace = {
  operation: "geometry-select-cells",
  entity_id: "room",
  part_id: "wall",
  asset_ref: "wall.asset",
  tree: {origin_m: [-1, 2, 0], root_size_m: 8},
  event_count: 0,
  traversal_complete: true,
  capture_complete: true,
};

test("a recursive highlight explains its scale and local bounds", () => {
  assert.equal(traversalCellLocation(trace, {action: "select", depth: 2, morton: 13}),
    "当前高亮是输入部件的体素检查格，细分层级 2，边长 2 m。部件局部范围为 X [5, 7]、Y [2, 4]、Z [2, 4] m。");
  const explanation = explainTraversal(trace, {action: "expand", depth: 1, morton: 0,
    state: "mixed", reason: "stored_children"});
  assert.match(explanation ?? "", /父格的完整范围/);
  assert.match(explanation ?? "", /子格边长 2 m/);
});

test("clipping a boundary cell preserves uncertainty instead of assigning it to a child", () => {
  const event: TraversalEvent = {action: "expand", depth: 1, morton: 0,
    state: "boundary", reason: "clip_to_requested_regions"};
  const explanation = explainTraversal(trace, event);
  assert.match(explanation ?? "", /无法指出材料落在哪个子格/);
  assert.match(explanation ?? "", /按未知处理/);
});

test("passage search candidates and the final route have distinct explanations", () => {
  const candidate = explainTraversal({...trace, passage: {axis: "x", region: {depth: 0, morton: 0},
    status: "unresolved", stop_reason: "path_uses_uncertain_cells", witness_kind: "possible_empty"}},
    {action: "search", depth: 1, morton: 0, state: "unknown", reason: "possible_void_candidate"});
  assert.match(candidate ?? "", /路线代价先比较待核实格数量/);

  const route = explainTraversal(trace, {action: "path", depth: 1, morton: 1, state: "unknown",
    reason: "possible_void_path", previous_cell: {depth: 1, morton: 0}});
  assert.match(route ?? "", /穿过公共面进入当前格/);
  assert.match(route ?? "", /还不能确认空域贯通/);
});
