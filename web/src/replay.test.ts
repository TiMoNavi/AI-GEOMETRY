import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { loadStepView, loadTimeline, previewFrame, previewStep } from "./replay.ts";

const example = (name: string) =>
  JSON.parse(readFileSync(new URL(`../../examples/m1/${name}.json`, import.meta.url), "utf8"));

test("recorded selection and positions survive repeated scrubs", () => {
  const archive = example("three_steps");
  const timeline = loadTimeline(archive);
  assert.deepEqual(timeline.frames.map(f => f.version), [0, 1, 1, 2]);
  assert.deepEqual(timeline.frames.map(f => f.cubes.length), [0, 27, 27, 27]);
  const selected = timeline.frames[2].selection;
  assert.equal(selected.length, 9);
  assert.deepEqual(selected, archive.steps[1].hit_ids);
  for (const t of [1, 0.5, 0, 0.25, 1]) {
    const { cubes, ghosts } = previewFrame(timeline, 3, t);
    assert.equal(ghosts.length, t ? 9 : 0);
    for (const [i, cube] of cubes.entries()) {
      const start = timeline.frames[2].cubes[i];
      assert.equal(cube.id, start.id);
      assert.equal(cube.selected, selected.includes(cube.id));
      assert.deepEqual(cube.corner, [start.corner[0], start.corner[1],
        start.corner[2] + (cube.selected ? 0.5 * t : 0)]);
    }
  }
  assert.equal(timeline.steps.length, 3);
  assert.deepEqual(previewFrame(timeline, 2, 0).cubes, timeline.frames[2].cubes);
});

test("world corner includes local grid address and translation", () => {
  const archive = example("three_steps");
  archive.initial_world = example("offset");
  archive.steps = [];
  const { cubes } = previewFrame(loadTimeline(archive), 0);
  assert.deepEqual(cubes[0].corner, [0.625, -0.75, 1.75]);
});

test("model leaves decode full-depth Morton addresses and inherit the entity selection", () => {
  const depth = 17;
  const coordinate = [1234, 5678, 9012];
  let morton = 0;
  for (let bit = depth - 1; bit >= 0; bit -= 1) {
    morton = morton * 8 + ((coordinate[0] >> bit) & 1) +
      (((coordinate[1] >> bit) & 1) << 1) + (((coordinate[2] >> bit) & 1) << 2);
  }
  const pitch = 1 / 2 ** depth;
  const step = loadStepView({
    branch: "main", step: 0, world_version: 0, selection: ["model-a"], entry: null,
    world: { format_version: 2, version: 0, parent_version: null, unit: "m", up_axis: "Z",
      cell_size_m: 0.25, entities: [{ id: "model-a", geometry_version: 0, local_cell: [0, 0, 0],
        translation_m: [3, 4, 5], geometry_ref: "sha256:model",
        local_bounds_m: { min: [0, 0, 0], max: [1, 1, 1] } }] },
    geometry_assets: { "sha256:model": { parts: [{ part_id: "mesh.0", octree: {
      origin_m: [-1, 0.5, 2], cell_size_m: pitch, root_size_m: 1,
      nodes: [{ depth, morton, state: "solid" }],
    } }] } },
  });
  assert.equal(step.frame.cubes.length, 1);
  const cube = step.frame.cubes[0];
  assert.equal(cube.selected, true);
  assert.equal(cube.size, pitch);
  assert.equal(cube.cellAddress?.morton, morton);
  assert.deepEqual(cube.corner, [3 - 1 + coordinate[0] * pitch,
    4 + 0.5 + coordinate[1] * pitch, 5 + 2 + coordinate[2] * pitch]);
  assert.deepEqual(step.frame.geometryBounds?.["model-a"], { min: [3, 4, 5], max: [4, 5, 6] });
});

test("model move previews preserve local voxel offsets and draw leaf-sized ghosts", () => {
  const before = { id: "model-a", geometry_version: 0, local_cell: [0, 0, 0] as [number, number, number],
    translation_m: [0.125, -0.5, 1] as [number, number, number], geometry_ref: "sha256:model",
    local_bounds_m: { min: [0, 0, 0] as [number, number, number], max: [1, 1, 1] as [number, number, number] } };
  const frame = { version: 1, selection: ["model-a"], cubes: [{
    id: "voxel-a", entityId: "model-a", partId: "mesh.0", localCorner: [0.5, 0, 0.75] as [number, number, number],
    corner: [1.625, 1.5, 3.75] as [number, number, number], size: 0.125, selected: true,
  }] };
  const entry = { animated: true, changes: [{ before, after: { ...before,
    geometry_version: 1, translation_m: [1.125, 1.5, 2] as [number, number, number] } }] } as Parameters<typeof previewStep>[1];
  const initial = previewStep(frame, entry, 0.25, 0);
  assert.deepEqual(initial.cubes[0].corner, [0.625, -0.5, 1.75]);
  assert.deepEqual(initial.ghosts, []);
  const middle = previewStep(frame, entry, 0.25, 0.5);
  assert.deepEqual(middle.cubes[0].corner, [1.125, 0.5, 2.75]);
  assert.deepEqual(middle.ghosts, [{ corner: [0.625, -0.5, 1.75], size: 0.125 }]);
});

test("failed edit keeps its cause and has an instantaneous unchanged frame", () => {
  const archive = example("three_steps");
  const failed = archive.steps[2];
  Object.assign(failed, { status: "failed", error: "missing ID", changes: [],
    hit_ids: [], version_after: failed.version_before });
  const timeline = loadTimeline(archive);
  assert.deepEqual(timeline.frames[3], timeline.frames[2]);
  assert.equal(timeline.steps[2].error, "missing ID");
  assert.equal(timeline.steps[2].animated, false);
  failed.selection_after = [];
  assert.throws(() => loadTimeline(archive), /第 3 步/);
});
