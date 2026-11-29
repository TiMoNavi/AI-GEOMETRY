import assert from 'node:assert/strict';
import test from 'node:test';
import { callNarrative, groupJournalCalls, type JournalCall } from './callNarrative.ts';
import { callTargetLabel, enrichSpatialCall, recordedTargetLabels } from './spatialReview.ts';
import { decisionFrame } from './decisionReview.ts';
import { pathEvidence, pathOffset, translationPath } from './translationReview.ts';
import type { VisualizationReceipt } from '../../model/visualization';

const oldReceipt: VisualizationReceipt = {schema_version: 1, kind: 'operation', targets: [],
  snapshot: {branch: 'main', step: 3, world_version: 2}, outcome: 'completed'};

test('read-only linear motion uses saved world poses and places each witness only at its recorded parameter', () => {
  const polygon = [[10, 0, 0], [11, 0, 0], [11, 1, 0]];
  const result = {moving_entity_id: 'moving', moving_part_id: 'one', fixed_entity_id: 'fixed', complete: true,
    coordinate_space: 'world', start_offset_m: [.1, .2, .3], displacement_m: [2, -2, 1], parameter_interval: [0, 1],
    first_boundary_contact_t: .25, penetration: true, penetration_witness: {contact_t: .5, points_m: [[0, 0, 0]]},
    end_support_contact: false, end_area_witness: {polygon_m: polygon}};
  const v = enrichSpatialCall({status: 'ok', tool: 'recorded_path', args: {}, result, visualization: oldReceipt}).visualization;
  assert.deepEqual(v.targets.map(t => [t.role, t.entity_id, t.part_id]), [['moving', 'moving', 'one'], ['obstacle', 'fixed', undefined]]);
  const path = v.translation_path!;
  assert.deepEqual(pathOffset(path, .5), [1.1, -.8, .8]);
  assert.equal(pathEvidence(path, 0), undefined);
  assert.equal(pathEvidence(path, .25), undefined);
  assert.deepEqual(pathEvidence(path, .5), {points: [[0, 0, 0]], polygons: []});
  assert.deepEqual(pathEvidence(path, 1)?.polygons, [polygon]);
  assert.equal(translationPath({...result, coordinate_space: 'local'}), undefined);
  assert.equal(translationPath({...result, start_offset_m: [0, null, 0]}), undefined);
  assert.equal(translationPath({...result, parameter_interval: [1, 2]}), undefined);
  assert.equal(translationPath({...result, fixed_entity_id: 'fixed…'}), undefined);
  assert.equal(translationPath({...result, omitted_fields: 3}), undefined);
  const support = translationPath({...result, support_witness: {polygon_m: polygon}, end_support_contact: true})!;
  assert.deepEqual(pathEvidence(support, 1)?.polygons, [polygon]);
});

test('decision frames use recorded target locations and keep recommendations separate from motion evidence', () => {
  const target = {entity_id: 'e', part_id: 'p', role: 'subject' as const, depth: 1, morton: 2};
  const receipt: VisualizationReceipt = {...oldReceipt, decision: {kind: 'regions', partial: true,
    selected_ids: ['C', 'B'], candidates: [{id: 'A', target}, {id: 'B', target: {...target, morton: 1}},
      {id: 'C', target: {...target, morton: 4}}, {id: 'D'}]}};
  const enriched = enrichSpatialCall({tool: 'arbitrary_reader', args: {}, result: {}, status: 'ok', visualization: receipt});
  assert.deepEqual(enriched.visualization.targets.map(t => [t.candidate_id, t.morton, t.state]),
    [['C', 4, 'select'], ['B', 1, 'select']]);
  assert.equal(decisionFrame(enriched.visualization, 'A').targets[0].state, 'visit');
  assert.deepEqual(decisionFrame(enriched.visualization, 'D').targets, []);
  const actions: VisualizationReceipt = {...receipt, kind: 'rotation_sweep', targets: [target],
    evidence: {points: [[1, 2, 3]]}, decision: {kind: 'actions', candidates: [{id: 'observe'}], selected_ids: ['observe']}};
  assert.equal(decisionFrame(actions, 'observe'), actions);
});

test('source distance receipts distinguish exact zero, a measured interval and a missing upper bound', () => {
  const base = {metric: 'unsigned_minimum_surface_to_surface_distance', unit: 'm'};
  const call = {tool: 'query_entity_relation', args: {}, status: 'ok' as const, visualization: oldReceipt};
  for (const [bounds, exact, expected] of [
    [[0, 0], true, '最短源表面距离 0 m'],
    [[0.4699997901916504, 0.4699997901916504], true, '最短源表面距离约 0.47 m'],
    [[2.0124611797, 2.129999876], false, '最短源表面距离区间约 [2.01246, 2.13] m'],
    [[3.7696153649, null], false, '最短源表面距离下界约 3.76962 m，上界未定'],
  ] as const) {
    const result = {...base, distance_interval_m: bounds, distance_exact: exact};
    assert.equal(enrichSpatialCall({...call, result}).visualization.result_summary, expected);
    assert.equal(callNarrative({...call, result, source: 'mcp', started_at: '', id: 1,
      source_message: null, error: null}, '检查实体关系').conclusion, expected);
  }
  for (const result of [{...base, distance_interval_m: [3, 2]}, {...base, distance_interval_m: [null, null]},
    {...base, distance_interval_m: [0, 1], unit: 'mm'}]) {
    assert.equal(enrichSpatialCall({...call, result}).visualization.result_summary, undefined);
  }
});

test('room role names come only from explicit mappings in the same assistant report', () => {
  const turn = {trace_id: 'alpha', role: 'assistant', event_type: 'message'};
  const labels = recordedTargetLabels([
    {...turn, role: 'user', content: '- 柜子：C040'},
    {...turn, content: '- 椅子：C040\n- 画框：C030、C031\n| 窗框 C020 | 查询结果 |'},
    {...turn, trace_id: 'beta', content: '- 门扇：C040\n- 玻璃：C040'},
  ]);
  const query = {trace_id: 'alpha', visualization: {targets: [
    {entity_id: 'room', part_id: 'C040'}, {entity_id: 'room', part_id: 'C030'},
  ]}};
  assert.equal(callTargetLabel(query, labels), '椅子 C040 ↔ 画框 C030（本轮 AI 报告称谓）');
  assert.equal(callTargetLabel({...query, trace_id: 'beta'}, labels), 'C040 ↔ C030');
  assert.equal(callTargetLabel({...query, trace_id: null}, labels), 'C040 ↔ C030');
  assert.equal(labels.alpha.C031, '画框');
  assert.equal(labels.alpha.C020, '窗框');
});

test('a legacy occupancy measurement names its input and available detail', () => {
  const result = {selection: {part_id: 'chair', regions: [{depth: 0, morton: 0}]},
    volume_interval_m3: [0, 0.104], support_intervals_m: null, finest_cell_size_m: 0.1,
    projection: {bounds_center_uv_interval_m: null}, traversal: {visited_nodes: 289, node_reads: 140}};
  const v = enrichSpatialCall({tool: 'geometry-measure-cells', args: {}, result, status: 'ok', visualization: oldReceipt}).visualization;
  assert.match(v.evidence_summary ?? '', /根格 D0.*访问 289 个格.*读取 140 个存储节点.*100 mm.*逐格顺序未记录/);
});

test('a legacy clearance result shows lower-bound candidates independently of upper-bound witnesses', () => {
  const header = {root_size_m: 2, root_origin_m: [1, 0, 0], translation_m: [4, -2, 0], rotation_axes: [-2, 1, 3]};
  const call = {tool: 'geometry-measure-cell-clearance', args: {moving: {entity_id: 'room', part_id: 'chair'},
    fixed: {entity_id: 'room', part_id: 'door'}}, result: {distance_interval_m: [0.4, null], moving: header,
    fixed: header, lower_candidate: {a: {depth: 1, morton: 1}, b: {depth: 2, morton: 2}}, upper_witness: null},
    status: 'ok', visualization: oldReceipt};
  const v = enrichSpatialCall(call).visualization;
  assert.equal(v.result_summary, '距离下界约 0.4 m，上界未定');
  assert.equal(v.outcome, 'unresolved');
  assert.deepEqual(v.targets.map(t => t.part_id), ['chair', 'door']);
  assert.deepEqual(v.targets[0].local_bounds_m, {min: [2, 0, 0], max: [3, 1, 1]});
  assert.deepEqual(v.targets[1].world_pose?.axes, [-2, 1, 3]);
  assert.equal(v.evidence?.segments, undefined);
});

test('a clearance review separates a certified lower-bound guide from material witnesses', () => {
  const header = {root_size_m: 2, root_origin_m: [0, 0, 0], translation_m: [0, 0, 0],
    rotation_axes: [1, 2, 3]};
  const other = {...header, root_origin_m: [1.5, 0, 0]};
  const result = {distance_interval_m: [0.5, null], pair_tests: 17, stop_reason: 'occupancy_resolution_limit',
    interference: {status: 'separated'}, lower_candidate: {a: {depth: 1, morton: 0}, b: {depth: 1, morton: 0}},
    upper_witness: null, moving: header, fixed: other};
  const call = {tool: 'geometry-measure-cell-clearance',
    args: {moving: {entity_id: 'room', part_id: 'chair'}, fixed: {entity_id: 'room', part_id: 'wall'}},
    result, status: 'ok', visualization: oldReceipt};
  const v = enrichSpatialCall(call).visualization;
  assert.match(v.evidence_summary ?? '', /chair 与 wall.*材料间距/);
  assert.match(v.evidence_summary ?? '', /17 对格子/);
  assert.match(v.evidence_summary ?? '', /下界候选格.*chair D1.*wall D1/);
  assert.match(v.evidence_summary ?? '', /没有取得来自两侧实格的一对材料点/);
  assert.deepEqual(v.evidence?.guide_segments, [[[1, 0.5, 0.5], [1.5, 0.5, 0.5]]]);
  assert.equal(v.evidence?.segments, undefined);

  result.upper_witness = {a: {world_point_m: [1, 0.5, 0.5]}, b: {world_point_m: [1.5, 0.5, 0.5]}};
  const witnessed = enrichSpatialCall({...call, result}).visualization;
  assert.deepEqual(witnessed.evidence?.segments, [[[1, 0.5, 0.5], [1.5, 0.5, 0.5]]]);
  assert.match(witnessed.evidence_summary ?? '', /来自两侧确认有材料的实格/);
});

test('clearance display does not invent a line for a non-axis-aligned candidate', () => {
  const header = {root_size_m: 2, root_origin_m: [0, 0, 0], translation_m: [0, 0, 0],
    rotation_axes: [[.707, -.707, 0], [.707, .707, 0], [0, 0, 1]]};
  const call = {tool: 'geometry-measure-cell-clearance',
    args: {moving: {entity_id: 'room', part_id: 'chair'}, fixed: {entity_id: 'room', part_id: 'wall'}},
    result: {distance_interval_m: [0.5, null], lower_candidate: {a: {depth: 1, morton: 0}, b: {depth: 1, morton: 0}},
      moving: header, fixed: header}, status: 'ok', visualization: oldReceipt};
  const v = enrichSpatialCall(call).visualization;
  assert.equal(v.evidence?.guide_segments, undefined);
});

test('forked rotation locates its pivot on the resulting branch and preserves an idempotent replay position', () => {
  const call = {tool: 'geometry-rotate', args: {pivot_m: [4.6, -2, 0], angle_deg: 90},
    result: {step: {tool: 'geometry-rotate', step: 3}}, after: {head: 3, branch: 'branch-1', world_version: 3},
    status: 'ok', visualization: oldReceipt};
  const v = enrichSpatialCall(call).visualization;
  assert.deepEqual(v.snapshot, {branch: 'branch-1', step: 3, world_version: 3});
  assert.deepEqual(v.evidence?.points, [[4.6, -2, 0]]);
  assert.equal(enrichSpatialCall({...call, stages: [{name: 'receipt'}]}).visualization, oldReceipt);
});

test('only a point transformed to world space is drawn directly in the world', () => {
  const call = {tool: 'geometry-transform-datum', args: {}, result: {target_entity_id: null,
    datum: {kind: 'point', point_m: [1, 2, 3]}}, status: 'ok', visualization: oldReceipt};
  assert.deepEqual(enrichSpatialCall(call).visualization.evidence?.points, [[1, 2, 3]]);
  assert.equal(enrichSpatialCall({...call, result: {...call.result, target_entity_id: 'chair'}}).visualization.evidence, undefined);
});

function rotationCall(step: number, firstContact: number | null, interval: {start_deg: number; end_deg: number;
  include_start: boolean; include_end: boolean}[], sourceMessage: string): JournalCall {
  return {
    id: step,
    tool: 'motion-check-rotation',
    title: '检查连续旋转',
    source: 'mcp',
    status: 'ok',
    started_at: '2026-11-28T00:00:00Z',
    source_message: sourceMessage,
    args: {branch: 'branch-1', step},
    result: {
      branch: 'branch-1', step, complete: true, first_contact_deg: firstContact,
      contact_intervals_deg: interval,
      overlap_intervals_deg: interval.length && firstContact !== null
        ? [{start_deg: interval[0].start_deg, end_deg: interval[0].end_deg, include_start: false, include_end: false}]
        : [],
      unresolved_intervals_deg: [],
    },
    error: null,
  };
}

test('rotation narrative shows the saved intent and measured contact interval once', () => {
  const moved = rotationCall(3, 20.907612, [{start_deg: 20.907612, end_deg: 77.183256,
    include_start: true, include_end: true}], '连续检查 branch-1 第 3 步门扇与移动后椅子的接触、穿入及覆盖完整性。');
  const narrative = callNarrative(moved, '检查连续旋转');
  assert.equal(narrative.action, moved.source_message);
  assert.equal(narrative.conclusion,
    '首次接触 20.9076° · 接触角区间 [20.9076°, 77.1833°] · 穿入区间 (20.9076°, 77.1833°) · 未决区间为空 · 查询完整');
  assert.equal(narrative.context, '');
});

test('clear result and distinct snapshots remain separately understandable', () => {
  const original = rotationCall(1, null, [], '连续检查 branch-1 第 1 步门扇与原位椅子的首次接触及完整性。');
  const narrative = callNarrative(original, '检查连续旋转');
  assert.equal(narrative.conclusion,
    '首次接触无 · 接触角区间为空 · 穿入区间为空 · 未决区间为空 · 查询完整');
  assert.equal(groupJournalCalls([original, {...original, id: 2}]).length, 1);
  assert.equal(groupJournalCalls([original, rotationCall(3, 0.5, [], '对不同快照重复同一检查。')]).length, 2);
});

test('failure and retry remain separate and retain the error', () => {
  const failed: JournalCall = {
    id: 1, tool: 'query_entity_bounds', source: 'mcp', status: 'failed',
    started_at: '2026-11-28T00:00:00Z', source_message: '测量椅子边界。',
    args: {entity_id: 'chair'}, result: null, error: '对象不存在',
  };
  const retry = {...failed, id: 2, status: 'ok' as const, error: null, result: {distance_m: 0.25}};
  assert.equal(callNarrative(failed, '测量实体边界').conclusion, '对象不存在');
  assert.equal(groupJournalCalls([failed, retry]).length, 2);
});
