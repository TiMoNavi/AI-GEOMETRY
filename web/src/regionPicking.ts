import type { Cube, Vec3 } from "./replay";

export interface Bounds { min: Vec3; max: Vec3 }
export interface RegionAddress {
  entity_id: string;
  part_id?: string;
  depth?: number;
  morton?: number;
}
export interface RegionPick extends RegionAddress { world_bounds_m: Bounds }

export function pickRegion(cube: Cube, cellSize: number, depth: number | null): RegionPick {
  const entity_id = cube.entityId ?? cube.id;
  const address = cube.cellAddress;
  let width = cube.size ?? cellSize;
  if (depth === null || !address || !cube.partId) {
    return { entity_id, world_bounds_m: cube.entityBounds ?? {
      min: cube.corner, max: cube.corner.map(value => value + width) as Vec3,
    } };
  }

  // Walk the stored leaf's ancestors. Number division keeps all 51 Morton bits at depth 17.
  const level = Math.min(address.depth, Math.max(0, Math.trunc(depth)));
  const min: Vec3 = [...cube.corner];
  let morton = address.morton;
  for (let i = address.depth; i > level; i--) {
    const octant = morton % 8;
    for (let axis = 0; axis < 3; axis++) {
      if (octant & (1 << axis)) min[axis] -= width;
    }
    width *= 2;
    morton = Math.floor(morton / 8);
  }
  return { entity_id, part_id: cube.partId, depth: level, morton,
    world_bounds_m: { min, max: min.map(value => value + width) as Vec3 } };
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
