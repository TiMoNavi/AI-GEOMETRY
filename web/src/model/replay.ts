import { identityAxes, matrix, isMatrix, dot, worldPoint, worldBounds, cubeBounds, compose,
  type Rotation, type Matrix3, type Pose, type Vec3 } from "../geometry/pose.ts";
export type { Vec3 } from "../geometry/pose.ts";

interface Entity {
  id: string;
  kind?: "assembly";
  parent_id?: string;
  geometry_version: number;
  local_cell?: Vec3;
  translation_m: Vec3;
  rotation_axes?: Rotation;
  geometry_ref?: string;
  local_bounds_m?: { min: Vec3; max: Vec3 };
}

export interface Cube {
  id: string;
  entityId?: string;
  partId?: string;
  cellAddress?: { depth: number; morton: number };
  maxDepth?: number;
  interior?: boolean;
  sourceReadable?: boolean;
  boundary?: boolean;
  surfaceRefs?: number[];
  entityBounds?: { min: Vec3; max: Vec3 };
  entityLocalBounds?: { min: Vec3; max: Vec3 };
  size?: number;
  localCorner?: Vec3;
  worldPose?: Pose;
  corner: Vec3;
  selected: boolean;
}

export interface Frame {
  version: number;
  cubes: Cube[];
  selection: string[];
  entities?: FrameEntity[];
  geometryBounds?: Record<string, { min: Vec3; max: Vec3 }>;
}

export interface FrameEntity {
  id: string;
  kind: "cube" | "model" | "assembly";
  geometry_version: number;
  geometry_ref?: string;
  part_ids?: string[];
  part_bounds_m?: Record<string, { min: Vec3; max: Vec3 }>;
  parent_id: string | null;
  translation_m: Vec3;
  world_translation_m: Vec3;
  rotation_axes?: Rotation;
  world_rotation_axes: Rotation;
}

export interface Ghost {
  corner: Vec3;
  size: number;
  pose?: Pose;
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
  refinement?: { splits: number; unresolved: number };
  turn?: { direction: Vec3; pivot: Vec3; angleDeg: number };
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

function number(value: unknown): number {
  check(typeof value === "number" && Number.isFinite(value), "数值无效");
  return value;
}

function vector(value: unknown, integral = false): Vec3 {
  const a = array(value);
  check(a.length === 3 && a.every(integral ? Number.isSafeInteger : Number.isFinite), "坐标无效");
  return [Number(a[0]), Number(a[1]), Number(a[2])];
}

function rotationAxes(raw: unknown): Rotation {
  if (Array.isArray(raw) && Array.isArray(raw[0])) {
    check(raw.length === 3, "旋转矩阵需要三行");
    const rows = raw.map(row => vector(row)) as Matrix3;
    for (let i = 0; i < 3; ++i) for (let j = i; j < 3; ++j)
      check(Math.abs(dot(rows[i], rows[j]) - Number(i === j)) < 1e-8, "旋转矩阵必须正交");
    const [x, y, z] = rows;
    const cross: Vec3 = [x[1]*y[2] - x[2]*y[1], x[2]*y[0] - x[0]*y[2], x[0]*y[1] - x[1]*y[0]];
    check(dot(cross, z) > 0, "旋转不能包含镜像");
    return rows;
  }
  const axes = vector(raw, true);
  const indices = axes.map(Math.abs);
  check(indices.every(i => i >= 1 && i <= 3) && new Set(indices).size === 3, "旋转轴排列无效");
  const [x, y, z] = indices;
  const inversions = Number(x > y) + Number(x > z) + Number(y > z);
  check(Math.sign(axes[0] * axes[1] * axes[2]) === (-1) ** inversions, "旋转不能包含镜像");
  return axes;
}

function cubeCorner(pose: Pose, localCorner: Vec3, width: number): Vec3 {
  const corner = cubeBounds(pose, localCorner, width).min;
  check(corner.every(Number.isFinite), "世界坐标溢出");
  return corner;
}

function entity(value: unknown): Entity {
  const e = object(value);
  const id = text(e.id);
  check(id.trim(), "实体 ID 为空");
  const base: Entity = { id, geometry_version: integer(e.geometry_version),
    local_cell: vector(e.local_cell, true), translation_m: vector(e.translation_m) };
  if (e.rotation_axes !== undefined) base.rotation_axes = rotationAxes(e.rotation_axes);
  if (e.parent_id != null) {
    base.parent_id = text(e.parent_id);
    check(base.parent_id.trim(), "父节点 ID 为空");
  }
  if (e.kind === "assembly") {
    check(e.geometry_ref == null && e.local_bounds_m == null && base.local_cell!.every(n => n === 0),
      "装配节点不能携带几何");
    return { ...base, kind: "assembly" };
  }
  if (typeof e.geometry_ref === "string") {
    const bounds = object(e.local_bounds_m);
    const minimum = vector(bounds.min);
    const maximum = vector(bounds.max);
    check(minimum.every((value, axis) => value < maximum[axis]), "几何局部包围盒无效");
    return { ...base, geometry_ref: text(e.geometry_ref),
      local_bounds_m: { min: minimum, max: maximum } };
  }
  return base;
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
    equalList(a.local_cell ?? [], b.local_cell ?? []) && equalList(a.translation_m, b.translation_m) &&
    equalList(matrix(a.rotation_axes ?? identityAxes).flat(), matrix(b.rotation_axes ?? identityAxes).flat()) &&
    a.kind === b.kind && a.parent_id === b.parent_id && a.geometry_ref === b.geometry_ref &&
    JSON.stringify(a.local_bounds_m) === JSON.stringify(b.local_bounds_m);
}

type Positioned = { id: string; translation_m: Vec3; rotation_axes?: Rotation; parent_id?: string | null };

function resolveHierarchy<T extends Positioned>(entities: Iterable<T>, selection: Set<string>) {
  const children = new Map<string | null, T[]>();
  let count = 0;
  for (const entity of entities) {
    const parent = entity.parent_id ?? null;
    const siblings = children.get(parent);
    if (siblings) siblings.push(entity);
    else children.set(parent, [entity]);
    count++;
  }
  const poses = new Map<string, Pose & { selected: boolean }>();
  const pending = [...(children.get(null) ?? [])];
  while (pending.length) {
    const entity = pending.pop()!;
    const parent = entity.parent_id ? poses.get(entity.parent_id) : undefined;
    const localAxes = entity.rotation_axes ?? identityAxes;
    const translation = parent ? worldPoint(parent, entity.translation_m) : entity.translation_m;
    const axes = parent ? compose(parent.axes, localAxes) : localAxes;
    check(translation.every(Number.isFinite), "世界坐标溢出");
    poses.set(entity.id, { translation, axes, selected: selection.has(entity.id) || !!parent?.selected });
    for (const child of children.get(entity.id) ?? []) pending.push(child);
  }
  check(poses.size === count, "装配存在环或父节点缺失");
  return poses;
}

export function decodeMorton(morton: number, depth: number): Vec3 {
  const coordinate: Vec3 = [0, 0, 0];
  for (let level = 0; level < depth; level += 1) {
    const octant = Math.floor(morton / 8 ** (depth - level - 1)) % 8;
    coordinate[0] = coordinate[0] * 2 + (octant & 1);
    coordinate[1] = coordinate[1] * 2 + ((octant >> 1) & 1);
    coordinate[2] = coordinate[2] * 2 + ((octant >> 2) & 1);
  }
  return coordinate;
}

function snapshot(entities: Map<string, Entity>, size: number, version: number, selection: string[],
                 geometryAssets: Record<string, unknown> = {}): Frame {
  const poses = resolveHierarchy(entities.values(), new Set(selection));
  const frameEntities: FrameEntity[] = [];
  const cubes: Cube[] = [];
  const geometryBounds: Record<string, { min: Vec3; max: Vec3 }> = {};
  for (const entity of entities.values()) {
    const pose = poses.get(entity.id)!;
    const { translation, axes, selected } = pose;
    const frameEntity: FrameEntity = { id: entity.id, kind: entity.kind ?? (entity.geometry_ref ? "model" : "cube"),
      parent_id: entity.parent_id ?? null, geometry_version: entity.geometry_version, geometry_ref: entity.geometry_ref,
      translation_m: entity.translation_m, rotation_axes: entity.rotation_axes,
      world_translation_m: translation, world_rotation_axes: axes };
    frameEntities.push(frameEntity);
    if (entity.kind === "assembly") continue;
    if (!entity.geometry_ref) {
      const localCorner = (entity.local_cell ?? [0, 0, 0]).map(value => value * size) as Vec3;
      cubes.push({ id: entity.id, entityId: entity.id, corner: cubeCorner(pose, localCorner, size), localCorner,
        size, selected, worldPose: pose });
      continue;
    }
    geometryBounds[entity.id] = worldBounds(pose, entity.local_bounds_m!.min, entity.local_bounds_m!.max);
    check(Object.hasOwn(geometryAssets, entity.geometry_ref), `缺少几何资产 ${entity.geometry_ref}`);
    const asset = object(geometryAssets[entity.geometry_ref]);
    frameEntity.part_ids = [];
    const partBounds: NonNullable<FrameEntity["part_bounds_m"]> = Object.create(null);
    frameEntity.part_bounds_m = partBounds;
    for (const rawPart of array(asset.parts)) {
      const part = object(rawPart);
      const partId = text(part.part_id);
      frameEntity.part_ids.push(partId);
      if (part.bounds_m) {
        const bounds = object(part.bounds_m);
        partBounds[partId] = { min: vector(bounds.min), max: vector(bounds.max) };
      }
      const tree = object(part.octree);
      const nodes = array(tree.nodes);
      const completeBoundary = part.closed_mesh === true && part.occupancy_semantics === "solid_volume"
        && part.solid_topology != null && object(part.solid_topology).volume_classifiable === true
        && part.surface_evidence != null && object(part.surface_evidence).candidate_coverage === "conservative"
        && nodes.some(raw => object(raw).state === "boundary");
      const origin = vector(tree.origin_m);
      const pitch = number(tree.cell_size_m);
      const rootSize = number(tree.root_size_m);
      check(pitch > 0 && rootSize > 0, "几何体素格宽无效");
      const maxDepth = tree.max_depth === undefined ? Math.round(Math.log2(rootSize / pitch)) : integer(tree.max_depth);
      check(maxDepth >= 0 && maxDepth <= 17, "八叉树深度超出范围");
      for (const rawNode of nodes) {
        const node = object(rawNode);
        if (node.state !== "solid" && node.state !== "boundary") continue;
        const depth = integer(node.depth);
        const morton = integer(node.morton);
        check(depth <= maxDepth && morton < 8 ** depth, "体素地址超出范围");
        const width = rootSize / 2 ** depth;
        const address = decodeMorton(morton, depth);
        const localCorner = address.map((value, axis) => origin[axis] + value * width) as Vec3;
        const corner = cubeCorner(pose, localCorner, width);
        cubes.push({ id: JSON.stringify([entity.id, partId, depth, morton]), entityId: entity.id,
          partId, cellAddress: { depth, morton }, maxDepth, entityBounds: geometryBounds[entity.id],
          sourceReadable: typeof asset.source_blob_ref === "string" || (asset.source != null && object(asset.source).format === "angrid_native"),
          ...(completeBoundary && node.state === "solid" && { interior: true }),
          ...(node.state === "boundary" && {boundary: true,
            surfaceRefs: Array.isArray(node.surface_refs) ? node.surface_refs as number[] : undefined}),
          entityLocalBounds: entity.local_bounds_m,
          corner, localCorner, worldPose: pose, size: width,
          selected });
      }
    }
  }
  return { version, cubes, selection, geometryBounds, entities: frameEntities };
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
  let refinement: ReplayStep["refinement"];
  if (tool === "geometry-refine-region" && s.geometry_edit) {
    const edit = object(s.geometry_edit);
    refinement = { splits: integer(edit.splits), unresolved: array(edit.unresolved_boundary_leaves).length };
  }
  const args = object(s.args);
  let turn: ReplayStep["turn"];
  if (tool === "geometry-rotate" && s.status === "ok" && hits.length && args.axis !== undefined && args.angle_deg !== 0) {
    const axis = typeof args.axis === "string" ? ["x", "y", "z"].map(a => Number(a === args.axis)) as Vec3
      : vector(args.axis);
    const scale = Math.max(...axis.map(Math.abs));
    check(scale > 0, "旋转方向无效");
    const scaled = axis.map(v => v / scale);
    const length = Math.hypot(...scaled);
    const pivot = vector(args.pivot_m);
    // Choose an equivalent point on the axis near the coordinate origin. A pivot far
    // along the same line should not cost precision around an object near the origin.
    const dominant = axis.findIndex(v => Math.abs(v) === scale);
    const axisPoint = pivot.map((v, i) => v - pivot[dominant] * (axis[i] / axis[dominant])) as Vec3;
    turn = { direction: scaled.map(v => v / length) as Vec3, pivot: axisPoint, angleDeg: number(args.angle_deg) };
  }
  return { step: index, parent_step: parent, tool, args, source_message: text(s.source_message),
    hit_ids: hits, changes, version_before: before, version_after: after, selection_before: oldSelection,
    selection_after: selection, status: s.status, error,
    ...(refinement ? { refinement } : {}), turn, animated: !!turn || (tool === "translate" && changes.some(c => c.before !== null)) };
}

function loadWorld(raw: unknown) {
  const w = object(raw);
  const format = integer(w.format_version);
  check(format >= 1 && format <= 5, "不支持的存档版本");
  check(w.unit === "m" && w.up_axis === "Z", "存档需要米制、Z 轴向上");
  const cellSize = w.cell_size_m;
  check(typeof cellSize === "number" && Number.isFinite(cellSize) && cellSize > 0, "格宽无效");
  const initialVersion = integer(w.version);
  check(initialVersion === 0 ? w.parent_version === null : integer(w.parent_version) < initialVersion,
    "初始世界父版本无效");
  const entities = new Map<string, Entity>();
  for (const initial of array(w.entities).map(entity)) {
    check(format >= 3 || (!initial.parent_id && initial.kind !== "assembly"), "装配需要格式版本 3");
    check(format >= 4 || !initial.rotation_axes, "旋转需要格式版本 4");
    check(format >= 5 || !initial.rotation_axes || !isMatrix(initial.rotation_axes), "矩阵旋转需要格式版本 5");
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
  const geometryAssets = object(result.geometry_assets ?? {});
  const selection = ids(result.selection);
  check(result.world_version === version && selection.every(id => entities.has(id)), "步骤快照不一致");
  const frame = snapshot(entities, cellSize, version, selection, geometryAssets);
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
  const geometryAssets = object(record.geometry_assets ?? {});
  const frames = [snapshot(entities, cellSize, initialVersion, [], geometryAssets)];
  const steps = array(record.steps).map((rawStep, i) => {
    try {
      const step = loadStep(rawStep, i + 1, frames[i], entities);
      frames.push(snapshot(entities, cellSize, step.version_after, step.selection_after, geometryAssets));
      return step;
    } catch (error) {
      throw new Error(`第 ${i + 1} 步：${error instanceof Error ? error.message : String(error)}`);
    }
  });
  return { branch: text(record.branch), cellSize, steps, frames };
}

export function previewFrame(timeline: Timeline, step: number, progress = 1): { cubes: Cube[]; ghosts: Ghost[] } {
  const frame = timeline.frames[step];
  check(frame && Number.isInteger(step) && Number.isFinite(progress), "播放位置无效");
  return previewStep(frame, timeline.steps[step - 1], timeline.cellSize, progress);
}

function interpolateTurn(before: Pose, turn: NonNullable<ReplayStep["turn"]>, t: number): Pose {
  if (t === 0) return before;
  const [x,y,z] = turn.direction;
  const radians = (turn.angleDeg * t % 720) * (Math.PI / 180);
  const c = Math.cos(radians), s = Math.sin(radians), k = 2 * Math.sin(radians / 2) ** 2;
  const axes: Matrix3 = [[c+k*x*x, k*x*y-s*z, k*x*z+s*y], [k*x*y+s*z, c+k*y*y, k*y*z-s*x],
    [k*x*z-s*y, k*y*z+s*x, c+k*z*z]];
  // Rodrigues' displacement from the recorded pivot also describes a full turn,
  // whose saved initial and final positions can be identical.
  const [rx, ry, rz] = before.translation.map((v, i) => v - turn.pivot[i]);
  const tangent = [y*rz-z*ry, z*rx-x*rz, x*ry-y*rx];
  const [tx, ty, tz] = tangent;
  const inward = [y*tz-z*ty, z*tx-x*tz, x*ty-y*tx];
  const translation = before.translation.map((v, i) => v + s*tangent[i] + k*inward[i]) as Vec3;
  return { axes: compose(axes, before.axes), translation };
}

export function previewStep(frame: Frame, entry: ReplayStep | null | undefined, size: number, progress: number) {
  if (!entry?.animated) return { cubes: frame.cubes, ghosts: [] };
  const t = Math.min(1, Math.max(0, progress));
  if (entry.turn && t === 1) return { cubes: frame.cubes, ghosts: [] };
  const original = new Map<string, Entity>();
  for (const change of entry.changes) {
    if (change.before) original.set(change.after.id, change.before);
  }
  const beforePoses = frame.entities && resolveHierarchy<Positioned>(
    frame.entities.map(entity => original.get(entity.id) ?? entity), new Set(entry.turn ? entry.hit_ids : original.keys()));
  const ghosts: Ghost[] = [];
  const turnPoses = new Map<string, Pose>();
  const movingBounds = new Map<string, NonNullable<Cube["entityBounds"]>>();
  const cubes = frame.cubes.map(cube => {
    const entityId = cube.entityId ?? cube.id;
    const before = original.get(entityId);
    const oldPose = beforePoses?.get(entityId);
    const pose = oldPose?.selected ? oldPose : !beforePoses && before
      ? { translation: before.translation_m, axes: before.rotation_axes ?? identityAxes } : undefined;
    if (!pose) return cube;
    const localCorner = cube.localCorner ?? (before?.local_cell ?? [0, 0, 0]).map(v => v * size) as Vec3;
    if (entry.turn && cube.worldPose) {
      let current = turnPoses.get(entityId);
      if (!current) {
        current = interpolateTurn(pose, entry.turn, t);
        turnPoses.set(entityId, current);
        if (cube.entityLocalBounds) movingBounds.set(entityId,
          worldBounds(current, cube.entityLocalBounds.min, cube.entityLocalBounds.max));
      }
      return { ...cube, worldPose: current, corner: cubeCorner(current, localCorner, cube.size ?? size),
        entityBounds: movingBounds.get(entityId) };
    }
    const start = cubeCorner(pose, localCorner, cube.size ?? size);
    if (t > 0) ghosts.push(isMatrix(pose.axes)
      ? { corner: localCorner, size: cube.size ?? size, pose }
      : { corner: start, size: cube.size ?? size });
    if (t === 1) return cube;
    const corner = start.map((v, i) => v + (cube.corner[i] - v) * t) as Vec3;
    const shift = (point: Vec3) => point.map((v, i) => v + (corner[i] - cube.corner[i])) as Vec3;
    const worldPose = cube.worldPose && { ...cube.worldPose, translation: shift(cube.worldPose.translation) };
    if (!cube.entityBounds) return { ...cube, corner, worldPose };
    let entityBounds = movingBounds.get(entityId);
    if (!entityBounds) {
      entityBounds = { min: shift(cube.entityBounds.min), max: shift(cube.entityBounds.max) };
      movingBounds.set(entityId, entityBounds);
    }
    return { ...cube, corner, worldPose, entityBounds };
  });
  return { cubes, ghosts };
}
