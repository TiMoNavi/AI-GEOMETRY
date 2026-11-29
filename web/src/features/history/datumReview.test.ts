import assert from "node:assert/strict";
import test from "node:test";
import type { VisualizationReceipt } from "../../model/visualization";
import { addFitEvidence } from "./datumEvidence.ts";
import { enrichSpatialCall } from "./spatialReview.ts";

const receipt: VisualizationReceipt = {schema_version: 1, kind: "operation", targets: [],
  snapshot: {branch: "main", step: 2}, outcome: "completed"};

test("a leaf read keeps its recorded page even when the snapshot indexes more source faces", () => {
  const part = {entity_id: "assembly", part_id: "panel"};
  const page = [{face_id: 47, dimension: 2, vertices_m: [[1,0,0], [1,1,0], [0,1,0]]}];
  const call = enrichSpatialCall({tool: "geometry-read-cell-surface", args: part, status: "ok",
    result: {address: {depth: 3, morton: 123}, offset: 16, next_offset: 32, patches: page, coordinate_space: "asset_local"},
    visualization: {...receipt, targets: [{...part, role: "subject"}]} as VisualizationReceipt});
  assert.deepEqual(call.visualization.material_view, {entity: "assembly", part: "panel", kind: "leaf",
    depth: 3, morton: 123, patches: page});
});

test("candidate plane is clipped to recorded support and transformed with the recorded part pose", () => {
  const evidence: NonNullable<VisualizationReceipt["evidence"]> = {};
  addFitEvidence({coordinate_space: "asset_local", candidate_datum: {kind: "plane", point_m: [0.5, 0.5, 0.5],
    normal: [1, 0, 0]}, rotation_axes: [2, -1, 3], translation_m: [4, 1, 0],
    support_bounds_m: {min: [0, 0, 0], max: [1, 1, 1]}}, evidence);
  assert.deepEqual(evidence.points, [[4.5, 0.5, 0.5]]);
  assert.equal(evidence.segments, undefined);
  assert.equal(evidence.datum_directions?.length, 1);
  assert(Math.abs(evidence.datum_directions![0][0][1] - 0.9330127018922193) < 1e-12);
  assert(Math.abs(evidence.datum_directions![0][1][1] - 0.06698729810778065) < 1e-12);
  assert.equal(evidence.datum_planes?.length, 1);
  assert(evidence.datum_planes?.[0].every(p => p[1] === 0.5));
});

test("fit reports distinguish an observed candidate from a certified plane", () => {
  const result = {status: "unresolved", kind: "plane", coordinate_space: "asset_local", stop_reason: "fitted_datum_misses_boundary_cells",
    selection: {entity_id: "room", part_id: "wall"}, candidate_datum: {kind: "plane", point_m: [.5, .5, .5], normal: [1, 0, 0]},
    rotation_axes: [1, 2, 3], translation_m: [0, 0, 0], boundary_cell_count: 28, recheck_total: 28,
    direction_error_upper_deg: 4, residual_interval_m: [.01, .04], support_bounds_m: {min: [0, 0, 0], max: [1, 1, 1]}};
  const call = enrichSpatialCall({tool: "geometry-fit-cell-datum", args: {kind: "plane", selection: {entity_id: "room", part_id: "wall"}},
    result, status: "ok", visualization: receipt});
  assert.equal(call.visualization?.outcome, "unresolved");
  assert.equal(call.visualization?.result_summary, "平面拟合未决");
  for (const phrase of ["28 个边界格", "方向误差上限 4°", "候选残差 [0.01, 0.04] m", "边界见证未全部落在拟合平面上"])
    assert((call.visualization?.evidence_summary ?? "").includes(phrase));
  assert.equal(call.visualization?.evidence?.datum_planes?.length, 1);
});

test("unresolved angle does not combine an unrecorded opposite fit", () => {
  const left = {selection: {part_id: "door"}, status: "unresolved", kind: "plane", coordinate_space: "asset_local",
    candidate_datum: {kind: "plane", point_m: [0.5, .5, .5], normal: [1, 0, 0]},
    rotation_axes: [1, 2, 3], translation_m: [0, 0, 0], boundary_cell_count: 40,
    direction_error_upper_deg: 12, residual_interval_m: [.01, .05],
    support_bounds_m: {min: [0, 0, 0], max: [1, 1, 1]}};
  const call = enrichSpatialCall({tool: "geometry-measure-cell-datum-angle",
    args: {left: {entity_id: "room", part_id: "door"}, right: {entity_id: "room", part_id: "wall"}},
    result: {status: "unresolved", left, omitted_fields: 2}, status: "ok", visualization: receipt});
  assert.equal(call.visualization?.result_summary, "夹角未决");
  assert.match(call.visualization?.evidence_summary ?? "", /候选平面.*右侧候选基准未完整保存/);
  assert.equal(call.visualization?.evidence?.datum_planes?.length, 1);
});

test("point transform pairs the recorded source and destination coordinates", () => {
  const call = enrichSpatialCall({tool: "geometry-transform-datum", args: {datum: {kind: "point", point_m: [.13, .95, .12]}},
    result: {source_entity_id: "C-room", target_entity_id: null, evidence_basis: "declared_analytic_datums",
      datum: {kind: "point", point_m: [3.42, -1.87, 0]}}, status: "ok", visualization: receipt});
  assert.equal(call.visualization?.result_summary, "C-room 局部点 (0.13, 0.95, 0.12) m → 世界坐标 (3.42, -1.87, 0) m");
  assert.match(call.visualization?.evidence_summary ?? "", /记录的刚体位姿.*没有读取源三角面/);
  assert.deepEqual(call.visualization?.evidence?.points, [[3.42, -1.87, 0]]);
});
