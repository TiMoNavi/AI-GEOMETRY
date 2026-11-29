import assert from "node:assert/strict";
import test from "node:test";
import type { Cube } from "../../model/replay.ts";
import type { VisualizationReceipt } from "../../model/visualization.ts";
import { ReviewCubeIndex, reviewStyle, reviewTargets } from "./reviewTargets.ts";

function leaf(partId: string, depth: number, morton: number, x: number): Cube {
  return {id: partId + "/" + depth + "/" + morton, entityId: "assembly", partId,
    cellAddress: {depth, morton}, localCorner: [x, 0, 0], corner: [x, 0, 0],
    size: 1 / 2 ** depth, worldPose: {translation: [2, 0, 0], axes: [1, 2, 3]},
    selected: false};
}

test("a recursive parent address resolves every stored descendant and ignores adjacent branches", () => {
  const cubes = [leaf("part-a", 2, 0, 0), leaf("part-a", 2, 1, .25),
    leaf("part-a", 2, 8, .5), leaf("part-b", 2, 0, 0)];
  const index = new ReviewCubeIndex(cubes);

  assert.deepEqual(index.resolve({entityId: "assembly", partId: "part-a", depth: 1, morton: 0,
    role: "recursive"}).matches.map(cube => cube.cellAddress?.morton), [0, 1]);
  assert.deepEqual(index.resolve({entityId: "assembly", partId: "part-a", depth: 0, morton: 0,
    role: "recursive"}).matches.map(cube => cube.cellAddress?.morton), [0, 1, 8]);
  assert.equal(index.resolve({entityId: "assembly", partId: "part-a", depth: 1, morton: 0,
    role: "recursive"}).pose?.translation[0], 2);
});

test("a requested child address remains visible when the stored octree stops at its ancestor", () => {
  const ancestor = leaf("part-a", 1, 0, 0);
  const index = new ReviewCubeIndex([ancestor, leaf("part-a", 1, 1, .5)]);

  assert.deepEqual(index.resolve({entityId: "assembly", partId: "part-a", depth: 3, morton: 5,
    role: "moving"}).matches, [ancestor]);
  assert.deepEqual(index.resolve({entityId: "assembly", partId: "part-a", depth: 3, morton: 5}).bounds,
    {min: [.125, 0, .125], max: [.25, .125, .25]});
  assert.deepEqual(index.resolve({entityId: "assembly", partId: "part-a", depth: 1, morton: 7}).bounds,
    {min: [.5, .5, .5], max: [1, 1, 1]});
});

test("review target assembly preserves both distance sides alongside recorded recursion cells", () => {
  const receipt: VisualizationReceipt = {schema_version: 1, kind: "geometry_evidence", snapshot: null,
    outcome: "running", targets: [
      {entity_id: "assembly", part_id: "part-a", role: "subject"},
      {entity_id: "assembly", part_id: "part-a", depth: 2, morton: 1, role: "moving"},
      {entity_id: "assembly", part_id: "part-b", depth: 2, morton: 3, role: "obstacle"},
    ]};

  const targets = reviewTargets(receipt, [{entity_id: "assembly", part_id: "part-a", depth: 2, morton: 1,
    state: "boundary"}]);
  assert.deepEqual(targets.map(target => target.role), ["moving", "obstacle", "recursive"]);
  assert.equal(targets.filter(target => target.entityId === "assembly" && target.partId === "part-a").length, 2);
});

test("search decisions use distinct, stable styles for selected, rejected and unresolved cells", () => {
  const selected = reviewStyle({entityId: "e", role: "subject", state: "accept"});
  const rejected = reviewStyle({entityId: "e", role: "subject", state: "reject"});
  const unresolved = reviewStyle({entityId: "e", role: "subject", state: "defer"});
  assert.notEqual(selected.fill, rejected.fill);
  assert.notEqual(selected.fill, unresolved.fill);
  assert.notEqual(rejected.fill, unresolved.fill);
  assert.notEqual(reviewStyle({entityId: "e", role: "moving"}).fill,
    reviewStyle({entityId: "e", role: "obstacle"}).fill);
});
