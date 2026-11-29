import type { Cube, Vec3 } from "../model/replay";
import { cubeBounds, isMatrix, type Pose } from "./pose.ts";

export interface Bounds { min: Vec3; max: Vec3; pose?: Pose }
export interface RegionAddress {
  entity_id: string;
  part_id?: string;
  depth?: number;
  morton?: number;
}
export interface RegionPick extends RegionAddress { world_bounds_m: Bounds; outline?: Bounds }

function parentMinimum(min: Vec3, width: Vec3, morton: number): Vec3 {
  const octant = morton % 8;
  return min.map((lo, axis) => lo - ((octant >> axis) & 1) * width[axis]) as Vec3;
}

/** Immediate octree container, in the same coordinate system as the recorded cell. */
export function parentCellBounds(bounds: Bounds, depth?: number, morton?: number): Bounds | undefined {
  if (depth === undefined || !Number.isInteger(depth) || depth < 1 || depth > 17 ||
      morton === undefined || !Number.isSafeInteger(morton) || morton < 0 || morton >= 8 ** depth) return;
  const widths = bounds.max.map((hi, axis) => hi - bounds.min[axis]) as Vec3;
  if (!widths.every(width => Number.isFinite(width) && width > 0)) return;
  const min = parentMinimum(bounds.min, widths, morton);
  return {min, max: min.map((lo, axis) => lo + 2 * widths[axis]) as Vec3};
}

/** Internal grid lines for the eight octants of a stored split, excluding the parent's outer edges. */
export function subdivisionLines(bounds: Bounds, action?: string, reason?: string): [Vec3, Vec3][] {
  if (action !== "expand" || reason !== "stored_children") return [];
  const {min, max} = bounds;
  const middle = min.map((lo, axis) => lo + (max[axis] - lo) / 2) as Vec3;
  const lines: [Vec3, Vec3][] = [];
  for (let axis = 0; axis < 3; axis++) {
    const across = (axis + 1) % 3;
    const up = (axis + 2) % 3;
    for (const [a, b] of [[min, middle], [middle, min], [middle, middle], [middle, max], [max, middle]]) {
      const start: Vec3 = [...min];
      start[across] = a[across];
      start[up] = b[up];
      const end: Vec3 = [...start];
      end[axis] = max[axis];
      lines.push([start, end]);
    }
  }
  return lines;
}

export function pickRegion(cube: Cube, cellSize: number, depth: number | null): RegionPick {
  const entity_id = cube.entityId ?? cube.id;
  const address = cube.cellAddress;
  let width = cube.size ?? cellSize;
  const pose = cube.worldPose && isMatrix(cube.worldPose.axes) ? cube.worldPose : undefined;
  if (depth === null || !address || !cube.partId) {
    const box = cube.entityLocalBounds ?? cubeBounds(undefined, cube.localCorner ?? cube.corner, width);
    return { entity_id, ...(pose && {outline: {...box, pose}}), world_bounds_m: cube.entityBounds ??
      cubeBounds(cube.worldPose, cube.localCorner ?? cube.corner, width) };
  }

  // Walk the stored leaf's ancestors. Number division keeps all 51 Morton bits at depth 17.
  const level = Math.min(address.depth, Math.max(0, Math.trunc(depth)));
  let min: Vec3 = [...(cube.worldPose && cube.localCorner ? cube.localCorner : cube.corner)];
  let morton = address.morton;
  for (let i = address.depth; i > level; i--) {
    min = parentMinimum(min, [width, width, width], morton);
    width *= 2;
    morton = Math.floor(morton / 8);
  }
  return { entity_id, part_id: cube.partId, depth: level, morton,
    ...(pose && {outline: {...cubeBounds(undefined, min, width), pose}}),
    world_bounds_m: cubeBounds(cube.worldPose, min, width) };
}

export function nextPickRegion(cube: Cube, cellSize: number, current: RegionAddress | null, targetDepth: number): RegionPick {
  if (current?.entity_id !== (cube.entityId ?? cube.id) || !cube.cellAddress || cube.partId === undefined) {
    return pickRegion(cube, cellSize, null);
  }
  const target = Math.min(Math.max(0, targetDepth), cube.maxDepth ?? cube.cellAddress.depth);
  const coarseDepth = Math.min(cube.cellAddress.depth, Math.ceil(target / 2));
  const coarse = pickRegion(cube, cellSize, coarseDepth);
  if (current.part_id === cube.partId && current.depth !== undefined && current.morton !== undefined &&
      current.depth >= coarseDepth &&
      Math.floor(current.morton / 8 ** (current.depth - coarseDepth)) === coarse.morton) {
    return pickRegion(cube, cellSize, target);
  }
  return coarse;
}
