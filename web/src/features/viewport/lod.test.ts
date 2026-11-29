import assert from "node:assert/strict";
import test from "node:test";
import { Group, Object3D, Ray, Vector3 } from "three";
import { pickSurfaceCut } from "./surfaceCutMeshes.ts";
import { maxProxyLevel, surfaceDisplayLevel } from "../../geometry/lod.ts";
import { buildDisplayTree, pickDisplayLeaf, storedResolution, visibleProxies } from "../../geometry/visibleLod.ts";
import { nextPickRegion, parentCellBounds, pickRegion, subdivisionLines } from "../../geometry/regionPicking.ts";
import type { Cube, Vec3 } from "../../model/replay";

function displayProxies(cubes: Cube[], size: number, level: number) {
  return visibleProxies(buildDisplayTree(cubes, size), level, () => true);
}

test("a recorded child has one immediate spatial parent, including at depth 17", () => {
  const cell = {min: [3, -4, 8] as Vec3, max: [5, -2, 10] as Vec3};
  assert.deepEqual(parentCellBounds(cell, 17, 8 ** 16 + 5), {min: [1, -4, 6], max: [5, 0, 10]});
  assert.deepEqual(parentCellBounds(cell, 1, 2), {min: [3, -6, 8], max: [7, -2, 12]});
  for (const [depth, morton] of [[0, 0], [2, 64], [1, -1], [2, 1.5], [18, 0]]) {
    assert.equal(parentCellBounds(cell, depth, morton), undefined);
  }
  assert.equal(parentCellBounds({min: cell.min, max: cell.min}, 1, 0), undefined);
});

test("only stored expansion draws the fifteen shared octant grid lines inside the addressed cell", () => {
  const box: {min: Vec3; max: Vec3} = {min: [-4, 3, 7], max: [0, 7, 11]};
  const lines = subdivisionLines(box, "expand", "stored_children");
  assert.equal(lines.length, 15);
  assert.equal(new Set(lines.map(line => JSON.stringify(line))).size, 15);
  const mid = [-2, 5, 9];
  for (const [a, b] of lines) {
    const axes = a.map((v, i) => v !== b[i] ? i : -1).filter(index => index !== -1);
    assert.equal(axes.length, 1);
    const axis = axes[0];
    assert.equal(a[axis], box.min[axis]);
    assert.equal(b[axis], box.max[axis]);
    assert.ok(a.some((v, i) => i !== axis && v === mid[i]));
    assert.ok(a.every((v, i) => [box.min[i], mid[i], box.max[i]].includes(v)));
  }
  assert.deepEqual(subdivisionLines(box, "expand", "clip_to_requested_regions"), []);
  assert.deepEqual(subdivisionLines(box, "select", "accepted_state"), []);
});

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

test("stored resolution uses occupied leaf addresses instead of the declared tree limit", () => {
  function leaf(partId: string, depth: number, morton: number, x: number, interior = false): Cube {
    return { id: `${partId}-${morton}`, entityId: "object", partId, maxDepth: 6,
      cellAddress: { depth, morton }, corner: [x, 0, 0], localCorner: [x, 0, 0],
      size: 1 / 2 ** depth, selected: true, interior };
  }
  const leaves = [leaf("a", 1, 0, 0), leaf("a", 3, 64, .5), leaf("a", 3, 65, .625),
    leaf("a", 3, 66, .5, true), leaf("b", 3, 64, .5)];
  assert.deepEqual(storedResolution(leaves, 1), { depth: 3, finest: .125, roots: {min: 1, max: 1} });
});

test("the refined surface picker preserves an aperture between drawn runs and selects the nearer part", () => {
  const group = new Group();
  const rim = new Object3D(), behind = new Object3D();
  rim.userData = {partKey: "rim", boxes: new Float32Array([
    0, 0, 0, 4, 1, 1, 0, 3, 0, 4, 1, 1, 0, 1, 0, 1, 2, 1, 3, 1, 0, 1, 2, 1])};
  behind.userData = {partKey: "back", boxes: new Float32Array([0, 0, -2, 4, 4, .5])};
  group.add(rim);
  const down = new Vector3(0, 0, -1);
  const through = new Ray(new Vector3(2, 2, 3), down);
  assert.equal(pickSurfaceCut(group, through, 0, 10), null);
  group.add(behind);
  assert.deepEqual(pickSurfaceCut(group, through, 0, 10), {key: "back", distance: 4.5});
  assert.deepEqual(pickSurfaceCut(group, new Ray(new Vector3(.5, 2, 3), down), 0, 10), {key: "rim", distance: 2});
});

test("surface detail zero through six uses each part's original D6 to D12 grid", () => {
  const roots = {min: .8, max: 6.4};
  assert.deepEqual(surfaceDisplayLevel(roots, 0, new URLSearchParams()),
    {level: 0, depth: 6, min: .0125, max: .1});
  assert.deepEqual(surfaceDisplayLevel(roots, null, new URLSearchParams("detail=6")),
    {level: 6, depth: 12, min: .8 / 4096, max: 6.4 / 4096});
  assert.equal(surfaceDisplayLevel({min: .8, max: 12.8}, null, new URLSearchParams()).level, 0);
  assert.equal(surfaceDisplayLevel(roots, null, new URLSearchParams("cell_m=.0125")).level, 3);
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

test("ray picks the occupied source leaf regardless of display level, including sparse holes and shared edges", () => {
  const cubes = grid(2);
  const tree = buildDisplayTree(cubes, 0.25);
  assert.equal(visibleProxies(tree, 1, () => true).length, 1);
  assert.equal(pickDisplayLeaf(tree, [0.46, 0.46, 3], [0, 0, -1]), "cube-1-1-1");
  assert.equal(pickDisplayLeaf(tree, [3, 0.46, 0.46], [-1, 0, 0]), "cube-1-1-1");
  assert.equal(pickDisplayLeaf(tree, [0.25, 0.25, 3], [0, 0, -1]), "cube-0-0-1");
  assert.equal(pickDisplayLeaf(tree, [0.46, 0.46, 3], [0, 0, -1], 0, 1), null);
  const sparse = buildDisplayTree(cubes.filter(c => c.corner[0] !== 0.25 || c.corner[1] !== 0.25), 0.25);
  assert.equal(pickDisplayLeaf(sparse, [0.46, 0.46, 3], [0, 0, -1]), null);
});

test("three clicks resolve entity, covered ancestor and target region on the same leaf", () => {
  const cube: Cube = {
    id: "leaf", entityId: "A", partId: "P", cellAddress: { depth: 4, morton: 4095 }, maxDepth: 4,
    entityBounds: { min: [1, 2, 3], max: [7, 8, 9] }, corner: [4.75, 5.75, 6.75], size: 0.25, selected: false,
  };
  const whole = nextPickRegion(cube, 0.25, null, 4);
  assert.deepEqual(whole, { entity_id: "A", world_bounds_m: cube.entityBounds });
  const area = nextPickRegion(cube, 0.25, whole, 4);
  assert.deepEqual(area, { entity_id: "A", part_id: "P", depth: 2, morton: 63,
    world_bounds_m: { min: [4, 5, 6], max: [5, 6, 7] } });
  const target = nextPickRegion(cube, 0.25, area, 4);
  assert.deepEqual(target, { entity_id: "A", part_id: "P", depth: 4, morton: 4095,
    world_bounds_m: { min: cube.corner, max: [5, 6, 7] } });
  assert.deepEqual(nextPickRegion(cube, 0.25, target, 4), target);
  assert.equal(nextPickRegion(cube, 0.25, { ...target, morton: 0 }, 4).depth, 2);
  assert.equal(nextPickRegion(cube, 0.25, { ...target, part_id: "other" }, 4).depth, 2);
  assert.equal(pickRegion(cube, 0.25, 0).world_bounds_m.min[0], 1);
  assert.equal(pickRegion(cube, 0.25, 1).depth, 1);
  const compressed = { ...cube, cellAddress: { depth: 1, morton: 7 }, size: 2 };
  assert.equal(nextPickRegion(compressed, 0.25, whole, 4).depth, 1);
  const native: Cube = { id: "v1", corner: [0, 0, 0], selected: false };
  assert.equal(nextPickRegion(native, 0.25, { entity_id: "v1" }, 4).depth, undefined);
});

test("ancestor addressing preserves all Morton bits up to the supported depth", () => {
  const high = 2 ** 17;
  const leaf: Cube = { id: "leaf", entityId: "A", partId: "P", cellAddress: { depth: 17, morton: 8 ** 17 - 1 },
    size: 1, corner: [high - 1, high - 1, high - 1], selected: false };
  const ancestor = pickRegion(leaf, 1, 15);
  assert.equal(ancestor.morton, 8 ** 15 - 1);
  assert.deepEqual(ancestor.world_bounds_m.min, [high - 4, high - 4, high - 4]);
});
