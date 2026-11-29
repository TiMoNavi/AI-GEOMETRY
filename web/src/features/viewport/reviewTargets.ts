import { decodeMorton, type Cube, type Vec3 } from "../../model/replay.ts";
import type { VisualizationReceipt, VisualizationCell, VisualizationTarget } from "../../model/visualization.ts";
import type { Bounds, Pose } from "../../geometry/pose";

export interface ReviewTarget {
  entityId: string;
  partId?: string;
  depth?: number;
  morton?: number;
  localBounds?: Bounds;
  worldPose?: Pose;
  role?: VisualizationTarget["role"] | "recursive";
  state?: string;
  reason?: string;
  traversal?: boolean;
}

export function reviewTargets(receipt: VisualizationReceipt, cells: VisualizationCell[]): ReviewTarget[] {
  const recordedParts = new Set(cells.map(cell => JSON.stringify([cell.entity_id, cell.part_id])));
  const targets = receipt.targets.filter(target => target.state || target.role !== "subject" ||
    !recordedParts.has(JSON.stringify([target.entity_id, target.part_id])));
  return [
    ...targets.map(target => ({
      entityId: target.entity_id, partId: target.part_id, depth: target.depth, morton: target.morton,
      role: target.role, state: receipt.traversal_event?.action ?? target.state, reason: receipt.traversal_event?.reason,
      traversal: !!receipt.traversal_event, localBounds: target.local_bounds_m, worldPose: target.world_pose,
    })),
    ...cells.map(cell => ({
      entityId: cell.entity_id, partId: cell.part_id, depth: cell.depth, morton: cell.morton,
        role: "recursive" as const, state: cell.state, localBounds: cell.bounds_m,
    })),
  ];
}

export interface ReviewStyle { fill: number; edge: number; priority: number }

const actions: Record<string, ReviewStyle> = {
  search: {fill: 0x71c9ae, edge: 0x11694f, priority: 60},
  path: {fill: 0x71c9ae, edge: 0x11694f, priority: 60},
  visit: {fill: 0x71c9ae, edge: 0x11694f, priority: 60},
  read: {fill: 0x71c9ae, edge: 0x11694f, priority: 60},
  measure: {fill: 0x71c9ae, edge: 0x11694f, priority: 60},
  select: {fill: 0x52ac87, edge: 0x146b4c, priority: 60},
  accept: {fill: 0x52ac87, edge: 0x146b4c, priority: 60},
  emit: {fill: 0x52ac87, edge: 0x146b4c, priority: 60},
  accumulate: {fill: 0x52ac87, edge: 0x146b4c, priority: 60},
  reject: {fill: 0xa3aeba, edge: 0x697684, priority: 50},
  prune: {fill: 0xa3aeba, edge: 0x697684, priority: 50},
  defer: {fill: 0xa89ae8, edge: 0x6652ae, priority: 50},
  expand: {fill: 0x81b3e1, edge: 0x336c9f, priority: 50},
  overlap: {fill: 0xef4444, edge: 0xb91c1c, priority: 100},
  contact: {fill: 0xf59e0b, edge: 0xb45309, priority: 90},
  unresolved: {fill: 0x818cf8, edge: 0x4338ca, priority: 80},
};
const recursionColors = [0xdbeafe, 0xbfdbfe, 0x93c5fd, 0x60a5fa, 0x3b82f6, 0x2563eb, 0x1d4ed8, 0x1e40af];

export function reviewStyle(target: ReviewTarget): ReviewStyle {
  if (target.role === "moving") return {fill: 0xf5bd68, edge: 0xa85c08, priority: target.depth === undefined ? 18 : 75};
  if (target.role === "obstacle") return {fill: 0x86b8e4, edge: 0x2e6599, priority: target.depth === undefined ? 18 : 75};
  let action = target.state ? actions[target.state] : undefined;
  if ((target.state === "search" || target.state === "path") && target.reason?.startsWith("possible_void"))
    action = {fill: 0xe6b56c, edge: 0x985306, priority: 60};
  if (action) return action;
  if (target.role === "surface") return {fill: 0x8ac8ad, edge: 0x287457, priority: 30};
  if (target.role === "recursive") {
    const level = Math.max(0, Math.min(recursionColors.length - 1, target.depth ?? 0));
    const occupancy: Record<string, number> = {
      solid: 0x55b78c, boundary: 0xf0ad4e, mixed: 0x71aee3, empty: 0xd7dddf, unknown: 0x9690dc,
    };
    if (target.state && occupancy[target.state] !== undefined)
      return {fill: occupancy[target.state], edge: recursionColors[level], priority: 20 + level};
    return {fill: recursionColors[level], edge: 0x1d4ed8, priority: 20 + level};
  }
  return {fill: 0xf4ad46, edge: 0xb66b13, priority: 10};
}

// Integer Morton prefixes at the maximum supported depth fit in 51 bits.
const mortonStart = (depth: number, morton: number) => morton * 8 ** (17 - depth);
interface CubeGroup { cubes: Cube[]; addressed?: {start: number; cube: Cube}[] }

// A leaf in this snapshot fixes the origin and pitch of every address in its part's octree.
function addressBounds(cube: Cube | undefined, depth: number, morton: number): Bounds | undefined {
  if (!cube?.cellAddress || !cube.localCorner || !cube.size) return;
  const {size, localCorner, cellAddress} = cube;
  const known = decodeMorton(cellAddress.morton, cellAddress.depth);
  const requested = decodeMorton(morton, depth);
  const width = size * 2 ** (cellAddress.depth - depth);
  const min = localCorner.map((value, axis) => value - known[axis] * size + requested[axis] * width) as Vec3;
  return {min, max: min.map(value => value + width) as Vec3};
}

export class ReviewCubeIndex {
  private groups = new Map<string, CubeGroup>();

  constructor(cubes: Cube[]) {
    for (const cube of cubes) {
      const entity = cube.entityId ?? cube.id;
      for (const part of cube.partId === undefined ? [null] : [null, cube.partId]) {
        const key = JSON.stringify([entity, part]);
        let group = this.groups.get(key);
        if (!group) this.groups.set(key, group = {cubes: []});
        group.cubes.push(cube);
      }
    }
  }

  resolve(target: ReviewTarget) {
    const group = this.groups.get(JSON.stringify([target.entityId, target.partId ?? null]));
    const cubes = group?.cubes ?? [];
    const pose = target.worldPose ?? cubes[0]?.worldPose;
    const {depth, morton, localBounds} = target;
    if (depth === undefined) {
      if (!localBounds) return {matches: cubes, pose};
      return {matches: cubes.filter(cube => cube.localCorner && cube.size && [0, 1, 2].every(axis =>
        cube.localCorner![axis] < localBounds.max[axis] && cube.localCorner![axis] + cube.size! > localBounds.min[axis])), pose};
    }
    if (!group || morton === undefined) return {matches: [], pose};
    group.addressed ??= cubes.flatMap(cube => cube.cellAddress ? [{
      start: mortonStart(cube.cellAddress.depth, cube.cellAddress.morton), cube,
    }] : []).sort((a, b) => a.start - b.start);
    const rangeStart = mortonStart(depth, morton), rangeEnd = mortonStart(depth, morton + 1);
    const atStart = (start: number) => {
      let left = 0, right = group.addressed!.length;
      while (left < right) {
        const middle = Math.floor((left + right) / 2);
        if (group.addressed![middle].start < start) left = middle + 1;
        else right = middle;
      }
      return left;
    };
    let left = atStart(rangeStart);
    const matches: Cube[] = [];
    for (let i = left; i < group.addressed.length && group.addressed[i].start < rangeEnd; i++) {
      const {cube} = group.addressed[i];
      if (cube.cellAddress!.depth >= depth) matches.push(cube);
    }
    for (let ancestorDepth = depth - 1; ancestorDepth >= 0; ancestorDepth--) {
      const ancestorMorton = Math.floor(morton / 8 ** (depth - ancestorDepth));
      const ancestorStart = mortonStart(ancestorDepth, ancestorMorton);
      left = atStart(ancestorStart);
      const ancestor = group.addressed[left];
      if (ancestor?.start === ancestorStart && ancestor.cube.cellAddress!.depth === ancestorDepth)
        matches.push(ancestor.cube);
    }
    const bounds = localBounds ?? (target.partId ? addressBounds(group.addressed[0]?.cube, depth, morton) : undefined);
    return {matches, pose, bounds};
  }
}
