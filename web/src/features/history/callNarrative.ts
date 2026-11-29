/** Text shown alongside the scene evidence for one recorded operation. */
export interface JournalCall {
  id: number;
  tool: string;
  title?: string;
  source: 'mcp' | 'browser' | 'http';
  status: 'ok' | 'failed' | 'running';
  started_at: string;
  before?: {branch: string; head: number; tip?: number};
  finished_at?: string | null;
  source_message: string | null;
  args?: unknown;
  result?: unknown;
  error: string | null;
  visualization?: {
    snapshot?: { branch: string; step: number } | null;
    targets?: {entity_id: string; part_id?: string; depth?: number; morton?: number}[];
    result_summary?: string;
    evidence_summary?: string;
  };
}

const record = (value: unknown) =>
  value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {};

function sentenceKey(text: string) {
  return text.replace(/\s+/g, '').replace(/[。.!！]+$/, '');
}

export function sourceSurfaceDistanceSummary(result: Record<string, unknown>): string {
  if (result.metric !== 'unsigned_minimum_surface_to_surface_distance' || result.unit !== 'm') return '';
  const bounds = result.distance_interval_m;
  if (!Array.isArray(bounds) || bounds.length !== 2) return '';
  const [lo, hi] = bounds;
  if (typeof lo !== 'number' || !Number.isFinite(lo) || lo < 0) return '';
  const format = (n: number) => Number(n.toPrecision(6)).toString();
  if (hi === null) return '最短源表面距离下界约 ' + format(lo) + ' m，上界未定';
  if (typeof hi !== 'number' || !Number.isFinite(hi) || hi < lo) return '';
  if (result.distance_exact === true && format(lo) === format(hi)) {
    const rounded = lo !== hi || lo !== Number(format(lo));
    return '最短源表面距离' + (rounded ? '约 ' : ' ') + format(lo) + ' m';
  }
  return '最短源表面距离区间约 [' + format(lo) + ', ' + format(hi) + '] m';
}

function recordedMeasures(result: Record<string, unknown>) {
  const format = (n: number) => Number(n.toPrecision(6)).toString();
  const measures: string[] = [];
  for (const [key, label, unit] of [
    ['first_contact_deg', '首次接触', '°'], ['distance_m', '距离', ' m'],
    ['angle_deg', '夹角', '°'], ['volume_m3', '体积', ' m³'], ['projected_area_m2', '投影面积', ' m²'],
    ['section_area_m2', '截面面积', ' m²'], ['part_count', '部件数', ''],
    ['source_triangle_count', '源三角面数', ''], ['returned_nodes', '返回格数', ''],
  ]) {
    const value = result[key];
    if (typeof value === 'number' && Number.isFinite(value)) measures.push(label + ' ' + format(value) + unit);
  }
  if ('first_contact_deg' in result && result.first_contact_deg === null && result.complete === true) {
    measures.unshift('首次接触无');
  }
  for (const [key, label] of [['contact_intervals_deg', '接触角区间'], ['overlap_intervals_deg', '穿入区间'],
    ['unresolved_intervals_deg', '未决区间']]) {
    const ranges = result[key];
    if (!Array.isArray(ranges)) continue;
    if (!ranges.length) { measures.push(label + '为空'); continue; }
    const rendered = ranges.map(item => {
      const {start_deg, end_deg, include_start, include_end} = record(item);
      if (typeof start_deg !== 'number' || typeof end_deg !== 'number' ||
          typeof include_start !== 'boolean' || typeof include_end !== 'boolean') return '…';
      return (include_start ? '[' : '(') + format(start_deg) + '°, ' + format(end_deg) + '°' + (include_end ? ']' : ')');
    });
    measures.push(label + ' ' + rendered.join('、'));
  }
  if (typeof result.complete === 'boolean') measures.push('查询' + (result.complete ? '完整' : '未完整'));
  if (Array.isArray(result.source_geometry_dimensions_m) && result.source_geometry_dimensions_m.length === 3 &&
      result.source_geometry_dimensions_m.every(n => typeof n === 'number' && Number.isFinite(n))) {
    measures.push('源模型尺寸 ' + result.source_geometry_dimensions_m.map(format).join(' × ') + ' m');
  }
  return measures.join(' · ');
}

export function callNarrative(call: JournalCall, title: string) {
  const receipt = call.visualization;
  const args = record(call.args);
  const result = record(call.result);
  const saved = call.source_message?.trim() ?? '';
  const genericSurfaceExport = call.tool === 'model-export-geometry' &&
    (saved === '在工作台查看历史源曲面' || saved.startsWith('读取当前快照的部件曲面'));
  const action = genericSurfaceExport ? '读取源曲面以显示三维模型'
    : saved && sentenceKey(saved) !== sentenceKey(title) && saved !== call.tool ? saved : title;
  const seen = new Set([sentenceKey(action)]);
  function distinct(value: string | null | undefined) {
    const text = value?.trim() ?? '';
    const key = sentenceKey(text);
    if (!key || seen.has(key)) return '';
    seen.add(key);
    return text;
  }

  // A saved receipt owns the verdict. Text formats here do not classify geometry.
  const conclusion = distinct(call.status === 'failed' ? call.error || '调用失败' : call.status === 'ok' ?
    receipt?.result_summary || sourceSurfaceDistanceSummary(result) || recordedMeasures(result) : '');
  const evidence = call.status === 'ok' ? distinct(receipt?.evidence_summary) : '';
  const branch = receipt?.snapshot?.branch ?? result.branch ?? args.branch;
  const step = receipt?.snapshot?.step ?? (Number.isInteger(result.step) ? result.step : args.step);
  const position = typeof branch === 'string' && typeof step === 'number' && Number.isInteger(step)
    ? branch + ' · 第 ' + step + ' 步' : '';
  const targets: Record<string, unknown>[] = receipt?.targets?.length ? receipt.targets :
    [args, {entity_id: args.entity_a_id, part_id: args.part_a_id}, {entity_id: args.entity_b_id, part_id: args.part_b_id}];
  const objects = [...new Set(targets.flatMap(target => {
    const entities = Array.isArray(target.entity_ids) ? target.entity_ids : [];
    const parts = Array.isArray(target.part_ids) ? target.part_ids : [];
    const entityObjects = entities.filter((value): value is string => typeof value === 'string')
      .flatMap(entity => parts.length ? parts.filter((value): value is string => typeof value === 'string')
        .map(part => entity + '/' + part) : [entity]);
    if (typeof target.entity_id !== 'string') return entityObjects;
    let text = target.entity_id + (typeof target.part_id === 'string' ? '/' + target.part_id : '');
    if (typeof target.depth === 'number' && Number.isInteger(target.depth)) text += ' D' + target.depth;
    if (typeof target.morton === 'number' && Number.isInteger(target.morton)) text += ' · Morton ' + target.morton;
    return [text, ...entityObjects];
  }))];
  const hasPosition = typeof branch === 'string' && typeof step === 'number' &&
    action.includes(branch) && action.includes('第 ' + step + ' 步');
  const context = [hasPosition ? '' : position, ...objects].filter(text => text && !action.includes(text));
  return {action, context: context.join(' · '), conclusion, evidence};
}

export function groupJournalCalls(calls: JournalCall[]): JournalCall[][] {
  const groups: JournalCall[][] = [];
  let previous = '';
  for (const call of calls) {
    // Even a repeated attempt can fail differently. Keep failures and running calls separate.
    const key = call.status === 'ok' && call.args && call.result ? JSON.stringify([
      call.tool, call.source_message, call.args, call.result, call.visualization,
    ]) : '';
    if (key && key === previous) groups[groups.length - 1].push(call);
    else groups.push([call]);
    previous = key;
  }
  return groups;
}
