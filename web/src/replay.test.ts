import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { loadTimeline, previewFrame } from "./replay.ts";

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
