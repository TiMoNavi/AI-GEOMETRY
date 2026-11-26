export type Vec3 = [number, number, number];

interface Entity {
  id: string;
  geometry_version: number;
  local_cell: Vec3;
  translation_m: Vec3;
}

export interface Cube {
  id: string;
  corner: Vec3;
  selected: boolean;
}

export interface Frame {
  version: number;
  cubes: Cube[];
  selection: string[];
}

export interface ReplayStep {
  step: number;
  parent_step: number | null;
  tool: string;
  args: Record<string, unknown>;
  source_message: string;
  hit_ids: string[];
  changes: { before: Entity | null; after: Entity }[];
  version_before: number;
  version_after: number;
  selection_before: string[];
  selection_after: string[];
  status: "ok" | "failed";
  error?: string;
  animated: boolean;
}

export interface Timeline {
  branch: string;
  cellSize: number;
  steps: ReplayStep[];
  frames: Frame[];
}

function check(condition: unknown, message: string): asserts condition {
  if (!condition) throw new Error(message);
}

function object(value: unknown): Record<string, unknown> {
  check(value !== null && typeof value === "object" && !Array.isArray(value), "预期 JSON 对象");
  return value as Record<string, unknown>;
}

function array(value: unknown): unknown[] {
  check(Array.isArray(value), "预期 JSON 数组");
  return value;
}

function text(value: unknown): string {
  check(typeof value === "string", "预期字符串");
  return value;
}

function integer(value: unknown): number {
  check(typeof value === "number" && Number.isSafeInteger(value) && value >= 0, "版本号无效");
  return value;
}

function vector(value: unknown, integral = false): Vec3 {
  const a = array(value);
  check(a.length === 3 && a.every(integral ? Number.isSafeInteger : Number.isFinite), "坐标无效");
  return [Number(a[0]), Number(a[1]), Number(a[2])];
}

function entity(value: unknown): Entity {
  const e = object(value);
  const id = text(e.id);
  check(id.trim(), "实体 ID 为空");
  return { id, geometry_version: integer(e.geometry_version), local_cell: vector(e.local_cell, true),
    translation_m: vector(e.translation_m) };
}

function ids(value: unknown): string[] {
  const list = array(value).map(text);
  check(new Set(list).size === list.length, "实体 ID 重复");
  return list;
}

function equalList<T>(a: T[], b: T[]): boolean {
  return a.length === b.length && a.every((item, i) => item === b[i]);
}

function equalEntity(a: Entity, b: Entity): boolean {
  return a.id === b.id && a.geometry_version === b.geometry_version &&
    equalList(a.local_cell, b.local_cell) && equalList(a.translation_m, b.translation_m);
}

function worldCorner(e: Entity, size: number): Vec3 {
  const corner = e.local_cell.map((v, i) => v * size + e.translation_m[i]) as Vec3;
  check(corner.every(Number.isFinite), "世界坐标溢出");
  return corner;
}

function snapshot(entities: Map<string, Entity>, size: number, version: number, selection: string[]): Frame {
  const selected = new Set(selection);
  const cubes: Cube[] = Array.from(entities.values(), e => {
    return { id: e.id, corner: worldCorner(e, size), selected: selected.has(e.id) };
  });
  return { version, cubes, selection };
}

function loadStep(raw: unknown, index: number, previous: Pick<Frame, "version" | "selection">, entities: Map<string, Entity>): ReplayStep {
  const s = object(raw);
  const parent = index === 1 ? null : index - 1;
  check(s.step === index && s.parent_step === parent, "步骤编号或父步骤不一致");
  const before = integer(s.version_before);
  const after = integer(s.version_after);
  const oldSelection = ids(s.selection_before);
  const selection = ids(s.selection_after);
  check(before === previous.version && equalList(oldSelection, previous.selection), "起始状态不一致");
  const hits = ids(s.hit_ids);
  const changes = array(s.changes).map(value => {
    const change = object(value);
    return { before: change.before === null ? null : entity(change.before), after: entity(change.after) };
  });
  check(s.status === "ok" || s.status === "failed", "未知执行状态");
  const tool = text(s.tool);
  let error: string | undefined;
  if (s.status === "failed") {
    error = text(s.error);
    check(error && before === after && !changes.length && !hits.length && equalList(oldSelection, selection),
      "失败步骤含有状态变更或缺少原因");
  } else {
    check(after === before + 1 || (after === before && !changes.length), "世界版本跳变");
    const hitSet = new Set(hits);
    const changed = new Set<string>();
    for (const change of changes) {
      const id = change.after.id;
      const current = entities.get(id);
      check(hitSet.has(id) && !changed.has(id), "变更与命中 ID 不一致");
      check(change.before === null ? !current : current && equalEntity(current, change.before),
        "实体起始状态不一致");
      changed.add(id);
      entities.set(id, change.after);
    }
    check([...hits, ...selection].every(id => entities.has(id)), "记录引用不存在的实体");
  }
  return { step: index, parent_step: parent, tool, args: object(s.args), source_message: text(s.source_message),
    hit_ids: hits, changes, version_before: before, version_after: after, selection_before: oldSelection,
    selection_after: selection, status: s.status, error,
    animated: tool === "translate" && changes.some(c => c.before !== null) };
}

function loadWorld(raw: unknown) {
  const w = object(raw);
  check(w.format_version === 1, "不支持的存档版本");
  check(w.unit === "m" && w.up_axis === "Z", "存档需要米制、Z 轴向上");
  const cellSize = w.cell_size_m;
  check(typeof cellSize === "number" && Number.isFinite(cellSize) && cellSize > 0, "格宽无效");
  const initialVersion = integer(w.version);
  check(initialVersion === 0 ? w.parent_version === null : integer(w.parent_version) < initialVersion,
    "初始世界父版本无效");
  const entities = new Map<string, Entity>();
  for (const initial of array(w.entities).map(entity)) {
    check(!entities.has(initial.id), "初始世界含重复实体 ID");
    entities.set(initial.id, initial);
  }
  return { cellSize, entities, initialVersion };
}

export interface StepView {
  branch: string;
  step: number;
  entry: ReplayStep | null;
  frame: Frame;
  cellSize: number;
}

export function loadStepView(raw: unknown): StepView {
  const result = object(raw);
  const branch = text(result.branch);
  const step = integer(result.step);
  const { cellSize, entities, initialVersion: version } = loadWorld(result.world);
  const selection = ids(result.selection);
  check(result.world_version === version && selection.every(id => entities.has(id)), "步骤快照不一致");
  const frame = snapshot(entities, cellSize, version, selection);
  if (step === 0) {
    check(result.entry === null, "初始状态含有调用记录");
    return { branch, step, frame, cellSize, entry: null };
  }
  const entry = object(result.entry);
  check(entry.version_after === version && equalList(ids(entry.selection_after), selection), "记录结果与快照不一致");
  // Restore only the changed entities to validate this single delta against its recorded result.
  for (const value of array(entry.changes)) {
    const change = object(value);
    const after = entity(change.after);
    const found = entities.get(after.id);
    check(found && equalEntity(after, found), "实体结果与快照不一致");
    if (change.before === null) entities.delete(after.id);
    else entities.set(after.id, entity(change.before));
  }
  const parsed = loadStep(entry, step, { version: integer(entry.version_before), selection: ids(entry.selection_before) }, entities);
  return { branch, step, frame, cellSize, entry: parsed };
}

export function loadTimeline(raw: unknown): Timeline {
  const record = object(raw);
  check(record.record_format === 1, "不支持的存档版本");
  const { cellSize, initialVersion, entities } = loadWorld(record.initial_world);
  const frames = [snapshot(entities, cellSize, initialVersion, [])];
  const steps = array(record.steps).map((rawStep, i) => {
    try {
      const step = loadStep(rawStep, i + 1, frames[i], entities);
      frames.push(snapshot(entities, cellSize, step.version_after, step.selection_after));
      return step;
    } catch (error) {
      throw new Error(`第 ${i + 1} 步：${error instanceof Error ? error.message : String(error)}`);
    }
  });
  return { branch: text(record.branch), cellSize, steps, frames };
}

export function previewFrame(timeline: Timeline, step: number, progress = 1): { cubes: Cube[]; ghosts: Vec3[] } {
  const frame = timeline.frames[step];
  check(frame && Number.isInteger(step) && Number.isFinite(progress), "播放位置无效");
  return previewStep(frame, timeline.steps[step - 1], timeline.cellSize, progress);
}

export function previewStep(frame: Frame, entry: ReplayStep | null | undefined, size: number, progress: number) {
  if (!entry?.animated) return { cubes: frame.cubes, ghosts: [] };
  const t = Math.min(1, Math.max(0, progress));
  const original = new Map<string, Vec3>();
  for (const change of entry.changes) {
    if (change.before) original.set(change.after.id, worldCorner(change.before, size));
  }
  const ghosts: Vec3[] = [];
  const cubes = frame.cubes.map(cube => {
    const start = original.get(cube.id);
    if (!start) return cube;
    if (t > 0) ghosts.push(start);
    if (t === 1) return cube;
    const corner = start.map((v, i) => v + (cube.corner[i] - v) * t) as Vec3;
    return { ...cube, corner };
  });
  return { cubes, ghosts };
}
