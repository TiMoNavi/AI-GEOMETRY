import assert from "node:assert/strict";
import test from "node:test";
import { maxProxyLevel, proxyEntityId } from "./lod.ts";
import { buildDisplayTree, visibleProxies } from "./visibleLod.ts";
import type { Cube } from "./replay";

function displayProxies(cubes: Cube[], size: number, level: number) {
  return visibleProxies(buildDisplayTree(cubes, size), level, () => true);
}

function grid(width: number, selected = new Set<string>()): Cube[] {
  const cubes: Cube[] = [];
  for (let z = 0; z < width; z += 1) {
    for (let y = 0; y < width; y += 1) {
      for (let x = 0; x < width; x += 1) {
        const id = `cube-${x}-${y}-${z}`;
        cubes.push({ id, corner: [x * 0.25, y * 0.25, z * 0.25], selected: selected.has(id) });
      }
    }
  }
  return cubes;
}

test("screen-space threshold responds monotonically to zoom and user detail", () => {
  assert.equal(maxProxyLevel(24, 12), 0);
  assert.equal(maxProxyLevel(3, 12), 2);
  assert.equal(maxProxyLevel(3, 96), 5);
  assert.equal(maxProxyLevel(24, 4), 0);
});

test("only dense, aligned, uniformly selected blocks become display proxies", () => {
  const cubes = grid(4);
  const coarse = displayProxies(cubes, 0.25, 1);
  assert.equal(coarse.length, 8);
  assert.ok(coarse.every(proxy => proxy.ids.length === 8 && proxy.size === 0.5));
  assert.equal(displayProxies(cubes, 0.25, 2).length, 1);
  const selected = new Set(["cube-0-0-0"]);
  const mixed = displayProxies(grid(2, selected), 0.25, 1);
  assert.equal(mixed.length, 8);
  const gapped = grid(2).slice(1);
  assert.equal(displayProxies(gapped, 0.25, 1).length, 7);
});

test("non-lattice animation positions remain exact and never snap to a proxy", () => {
  const animated = grid(2).map(cube => cube.id === "cube-1-1-1"
    ? { ...cube, corner: [cube.corner[0] + 0.03125, cube.corner[1], cube.corner[2]] as [number, number, number] }
    : cube);
  const proxies = displayProxies(animated, 0.25, 1);
  assert.equal(proxies.length, animated.length);
  assert.deepEqual(proxies.find(proxy => proxy.ids[0] === "cube-1-1-1")?.corner,
    [0.28125, 0.25, 0.25]);
});

test("zoom and pan refine only intersecting branches of the same cached tree", () => {
  const roots = buildDisplayTree(grid(8), 0.25);
  const overview = visibleProxies(roots, 3, () => true);
  assert.equal(overview.length, 1);
  let checked = 0;
  const detail = visibleProxies(roots, 0, (corner) => {
    checked++;
    return corner.every(value => value < 0.5);
  });
  assert.equal(detail.length, 8);
  assert.ok(detail.every(proxy => proxy.ids.length === 1));
  assert.ok(checked < 512, `${checked} checks visited offscreen descendants`);
  const panned = visibleProxies(roots, 0, (corner, size) => corner.every(value => value + size > 1.5));
  assert.equal(panned.length, 8);
  assert.ok(panned.every(proxy => proxy.corner.every(value => value >= 1.5)));
});

test("display aggregation keeps imported parts and voxel pitches separate from legacy cubes", () => {
  const legacy = grid(2);
  const imported = grid(2).map((cube, index) => ({
    ...cube,
    id: JSON.stringify(["model-a", "part-a", 0, index]),
    entityId: "model-a",
    partId: "part-a",
    size: 0.125,
    corner: cube.corner.map(value => value / 2) as [number, number, number],
  }));
  const tree = buildDisplayTree([...legacy, ...imported], 0.25);
  const coarse = visibleProxies(tree, 1, () => true);
  assert.equal(coarse.length, 2);
  assert.deepEqual(coarse.map(proxy => [proxy.model, proxy.ids.length, proxy.leafSize]).sort(),
    [[false, 8, 0.25], [true, 8, 0.125]]);
  assert.equal(visibleProxies(tree, 0, () => true).length, 16);
});

test("proxy picking resolves the actual nearest entity on its hit surface", () => {
  const cubes = grid(2);
  const positions = new Map(cubes.map(cube => [cube.id, cube.corner]));
  const ids = cubes.map(cube => cube.id);
  assert.equal(proxyEntityId(ids, positions, [0.46, 0.46, 0.5], [0, 0, 1], 0.25), "cube-1-1-1");
  assert.equal(proxyEntityId(ids, positions, [0.5, 0.46, 0.46], [1, 0, 0], 0.25), "cube-1-1-1");
  assert.equal(proxyEntityId([], positions, [0, 0, 0], [0, 0, 1], 0.25), null);
});
