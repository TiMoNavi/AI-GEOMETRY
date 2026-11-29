import type { Cube, Vec3 } from "../model/replay";
import { cubeBounds, isMatrix, rotate, transpose, type Pose, type Bounds } from "./pose.ts";

export interface DisplayProxy {
  key: string;
  ids: string[];
  corner: Vec3;
  size: number;
  selected: boolean;
  leafSize: number;
  model: boolean;
  pose?: Pose;
}

interface Node {
  corner: Vec3;
  size: number;
  level: number;
  children: Node[];
  proxy?: DisplayProxy;
  pose?: Pose;
  worldBounds?: Bounds;
  stored?: boolean;
  interior?: boolean;
  partKey?: string;
}

export function storedResolution(cubes: Cube[], cellSize: number) {
  let depth = -1, finest = Infinity;
  let minRoot = Infinity, maxRoot = 0;
  for (const cube of cubes) {
    if (!cube.cellAddress) continue;
    depth = Math.max(depth, cube.cellAddress.depth);
    finest = Math.min(finest, cube.size ?? cellSize);
    const width = (cube.size ?? cellSize) * 2 ** cube.cellAddress.depth;
    minRoot = Math.min(minRoot, width);
    maxRoot = Math.max(maxRoot, width);
  }
  return depth === -1 ? null : { depth, finest, roots: {min: minRoot, max: maxRoot} };
}

// Build once per geometry/selection frame. Camera motion only traverses this tree.
export function buildDisplayTree(cubes: Cube[], cellSize: number): Node[] {
  const groups = new Map<string, Cube[]>();
  for (const cube of cubes) {
    // Translated instances and independently rebased parts each have their own lattice.
    const tilted = cube.worldPose && isMatrix(cube.worldPose.axes);
    const group = JSON.stringify([cube.partId === undefined && !tilted ? null : cube.entityId,
      cube.partId ?? null, cube.size ?? cellSize, !!cube.cellAddress, !!cube.interior]);
    const items = groups.get(group);
    if (items) items.push(cube);
    else groups.set(group, [cube]);
  }
  return Array.from(groups, ([key, items]) => {
    // Aggregate tilted voxels on their original lattice. One pose applies to the entire subtree.
    const pose = items[0].worldPose;
    const tilted = pose && isMatrix(pose.axes);
    const local = tilted ? items.map(c => ({ ...c, corner: c.localCorner! })) : items;
    const roots = alignedTree(local, items[0].size ?? cellSize, key);
    for (const root of roots) {
      root.stored = !!items[0].cellAddress;
      root.interior = items[0].interior;
      if (items[0].partId !== undefined) root.partKey = JSON.stringify([items[0].entityId, items[0].partId]);
    }
    if (!tilted) return roots;
    function place(node: Node) {
      node.worldBounds = cubeBounds(pose, node.corner, node.size);
      if (node.proxy) node.proxy.pose = pose;
      node.children.forEach(place);
    }
    for (const root of roots) { root.pose = pose; place(root); }
    return roots;
  }).flat();
}

function alignedTree(cubes: Cube[], cellSize: number, group: string): Node[] {
  const model = cubes[0].partId !== undefined;
  const leaves = cubes.map(({ corner, id, selected }) => ({
    corner, size: cellSize, level: 0, children: [],
    proxy: { corner, size: cellSize, key: `leaf:${group}:${id}`, ids: [id], selected, leafSize: cellSize, model },
  }));
  if (leaves.length < 2) return leaves;
  const origin: Vec3 = [Infinity, Infinity, Infinity];
  for (const { corner } of leaves) {
    for (let i = 0; i < 3; i++) origin[i] = Math.min(origin[i], corner[i]);
  }
  let layer = new Map<string, { coord: Vec3; node: Node }>();
  for (const leaf of leaves) {
    const scaled = leaf.corner.map((value, i) => (value - origin[i]) / cellSize);
    const coord = scaled.map(Math.round) as Vec3;
    const key = coord.join(",");
    // Playback interpolation and overlapping cubes can violate lattice assumptions.
    // Keep their exact leaf positions and identities for rendering and picking.
    if (scaled.some((n, i) => !Number.isSafeInteger(coord[i]) ||
        Math.abs(n - coord[i]) > Math.min(1e-9, 8 * Number.EPSILON * Math.max(1, Math.abs(n)))) ||
        layer.has(key)) return leaves;
    layer.set(key, { coord, node: leaf });
  }
  for (let level = 1; level <= 6 && layer.size > 1; level++) {
    const size = cellSize * 2 ** level;
    const parents = new Map<string, { coord: Vec3; node: Node }>();
    for (const { coord, node } of layer.values()) {
      const parentCoord = coord.map(n => Math.floor(n / 2)) as Vec3;
      const key = parentCoord.join(",");
      let parent = parents.get(key);
      if (!parent) {
        const corner = parentCoord.map((n, i) => origin[i] + n * size) as Vec3;
        parent = { coord: parentCoord, node: { corner, size, level, children: [] } };
        parents.set(key, parent);
      }
      parent.node.children.push(node);
    }
    for (const [key, { node }] of parents) {
      const { children } = node;
      const first = children[0].proxy;
      if (children.length === 8 && first && children.every(c => c.proxy?.selected === first.selected)) {
        node.proxy = { key: `block:${group}:${level}:${key}`, corner: node.corner, size, selected: first.selected,
          ids: children.flatMap(child => child.proxy!.ids), leafSize: cellSize, model };
      }
    }
    layer = parents;
  }
  return Array.from(layer.values(), item => item.node);
}

export function visibleProxies(
  roots: Node[], maxLevel: number | ((leafSize: number) => number),
  intersects: (corner: Vec3, size: number, max?: Vec3) => boolean,
  forceExpand: (proxy: DisplayProxy) => boolean = () => false,
): DisplayProxy[] {
  const proxies: DisplayProxy[] = [];
  function visit(node: Node) {
    if (!intersects(node.worldBounds?.min ?? node.corner, node.size, node.worldBounds?.max)) return;
    if (node.proxy && !forceExpand(node.proxy) &&
        node.level <= (typeof maxLevel === "number" ? maxLevel : maxLevel(node.proxy.leafSize))) proxies.push(node.proxy);
    else node.children.forEach(visit);
  }
  roots.forEach(visit);
  return proxies;
}

// Ray-test occupied source leaves in the cached tree, independently of which proxies were drawn.
// On a shared edge, break equal-distance ties by stable leaf ID at every display quality.
export function pickDisplayLeaf(roots: Node[], origin: Vec3, direction: Vec3, near = 0, far = Infinity,
  includeRoot: (root: Node) => boolean = () => true): string | null {
  let distance = far;
  let nearest: string | null = null;
  function visit(node: Node, eyePoint: Vec3, rayDirection: Vec3) {
    let entry = near;
    let exit = distance;
    for (let axis = 0; axis < 3; axis++) {
      const low = node.corner[axis];
      const high = low + node.size;
      const eye = eyePoint[axis];
      const velocity = rayDirection[axis];
      if (velocity === 0) {
        if (eye < low || eye > high) return;
      } else {
        const a = (low - eye) / velocity;
        const b = (high - eye) / velocity;
        entry = Math.max(entry, Math.min(a, b));
        exit = Math.min(exit, Math.max(a, b));
        if (entry > exit) return;
      }
    }
    if (node.level > 0) {
      node.children.forEach(child => visit(child, eyePoint, rayDirection));
    } else {
      const id = node.proxy!.ids[0];
      if (nearest === null || entry < distance || (entry === distance && id < nearest)) {
        nearest = id;
        distance = entry;
      }
    }
  }
  const rays = new Map<Pose, [Vec3, Vec3]>();
  for (const root of roots) {
    if (!includeRoot(root)) continue;
    const pose = root.pose;
    if (!pose || !isMatrix(pose.axes)) { visit(root, origin, direction); continue; }
    let ray = rays.get(pose);
    if (!ray) {
      const inverse = transpose(pose.axes);
      ray = [rotate(inverse, origin.map((v, i) => v - pose.translation[i]) as Vec3), rotate(inverse, direction)];
      rays.set(pose, ray);
    }
    visit(root, ...ray);
  }
  return nearest;
}
