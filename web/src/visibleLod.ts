import type { Cube, Vec3 } from "./replay";

export interface DisplayProxy {
  key: string;
  ids: string[];
  corner: Vec3;
  size: number;
  selected: boolean;
  leafSize: number;
  model: boolean;
}

interface Node {
  corner: Vec3;
  size: number;
  level: number;
  children: Node[];
  proxy?: DisplayProxy;
}

// Build once per geometry/selection frame. Camera motion only traverses this tree.
export function buildDisplayTree(cubes: Cube[], cellSize: number): Node[] {
  const groups = new Map<string, Cube[]>();
  for (const cube of cubes) {
    // Translated instances and independently rebased parts each have their own lattice.
    const group = JSON.stringify([cube.partId === undefined ? null : cube.entityId,
      cube.partId ?? null, cube.size ?? cellSize]);
    const items = groups.get(group);
    if (items) items.push(cube);
    else groups.set(group, [cube]);
  }
  return Array.from(groups, ([key, items]) =>
    alignedTree(items, items[0].size ?? cellSize, key)).flat();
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
  roots: Node[], maxLevel: number | ((leafSize: number) => number), intersects: (corner: Vec3, size: number) => boolean,
): DisplayProxy[] {
  const proxies: DisplayProxy[] = [];
  function visit(node: Node) {
    if (!intersects(node.corner, node.size)) return;
    if (node.proxy && node.level <= (typeof maxLevel === "number" ? maxLevel : maxLevel(node.proxy.leafSize))) proxies.push(node.proxy);
    else node.children.forEach(visit);
  }
  roots.forEach(visit);
  return proxies;
}

// Ray-test occupied source leaves in the cached tree, independently of which proxies were drawn.
// On a shared edge, break equal-distance ties by stable leaf ID at every display quality.
export function pickDisplayLeaf(roots: Node[], origin: Vec3, direction: Vec3, near = 0, far = Infinity): string | null {
  let distance = far;
  let nearest: string | null = null;
  function visit(node: Node) {
    let entry = near;
    let exit = distance;
    for (let axis = 0; axis < 3; axis++) {
      const low = node.corner[axis];
      const high = low + node.size;
      const eye = origin[axis];
      const velocity = direction[axis];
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
      node.children.forEach(visit);
    } else {
      const id = node.proxy!.ids[0];
      if (nearest === null || entry < distance || (entry === distance && id < nearest)) {
        nearest = id;
        distance = entry;
      }
    }
  }
  roots.forEach(visit);
  return nearest;
}
