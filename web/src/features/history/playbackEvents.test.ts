import assert from "node:assert/strict";
import test from "node:test";
import type { TraversalTrace } from "../../model/visualization.ts";
import { eventPageCovers, pageSize, playbackAdvance, playbackPrefetchOffsets, readEventPage, recordedKeyframes, samplePositions } from "./playbackEvents.ts";

const trace: TraversalTrace = {
  operation: "geometry-select-cells", entity_id: "wall", part_id: "panel", asset_ref: "asset",
  tree: {origin_m: [0, 0, 0], root_size_m: 8}, event_count: 0,
  traversal_complete: true, capture_complete: true,
  atoms: [{label: "检索", operation: "select", start: 0, count: 50},
    {label: "测量", operation: "measure", start: 50, count: 51}],
};

test("event pages validate exact sealed pages and allow a live partial last page", () => {
  const events = Array.from({length: pageSize}, (_, index) => ({action: "visit" + index}));
  assert.equal(readEventPage({offset: 0, total: 300, events}, 0, 128, true).total, 300);
  assert.throws(() => readEventPage({offset: 0, total: 300, events: events.slice(0, 10)}, 0, 128, true));
  assert.equal(readEventPage({offset: 128, total: 130, events: events.slice(0, 2)}, 128, 130, true).events.length, 2);
  assert.throws(() => readEventPage({offset: 128, total: 130, events: events.slice(0, 2)}, 128, 131, false));
});

test("long playback retains phase endpoints and samples across the full event range", () => {
  const positions = samplePositions(101, trace.atoms);
  assert.deepEqual(positions.slice(0, 3), [0, 9, 18]);
  assert.deepEqual(positions.slice(-3), [82, 91, 100]);
  assert.ok(positions.includes(49));
  assert.ok(positions.includes(50));
  assert.ok(positions.includes(100));
  assert.equal(new Set(positions).size, positions.length);
});

test("playback waits at a growing event tail and finishes at the sealed tail", () => {
  assert.equal(playbackAdvance(127, 128, true), "wait");
  assert.equal(playbackAdvance(127, 128, false), "finish");
  assert.equal(playbackAdvance(127, 130, true), 128);
  assert.equal(playbackAdvance(20, 100, true, [0, 25, 50, 99]), 25);
  assert.equal(playbackAdvance(20, 100, true, []), 21);
});

test("long playback retains off-grid decisions in chronological order and fills gaps within the sample budget", () => {
  const keyframes = recordedKeyframes(101, {stop: 100, select: 27, witness: 27, bulk_prune: 72,
    deepest: 38, clip: -1, prune: 101, expand: 1.5, unknown: 10});
  assert.deepEqual(keyframes.map(frame => frame.index), [100, 27, 27, 72, 38]);
  const samples = samplePositions(101, trace.atoms, keyframes);
  assert.deepEqual(samples, [...new Set(samples)].sort((a, b) => a - b));
  assert.equal(samples.length, 12);
  for (const expected of [0, 27, 38, 49, 50, 72, 100]) assert.ok(samples.includes(expected));
  for (const invalid of [-1, 101, 1.5]) assert.ok(!samples.includes(invalid));
  assert.deepEqual(samplePositions(101, trace.atoms, recordedKeyframes(101, {stop: 156})),
    samplePositions(101, trace.atoms));
});

test("sampled playback prefetches the page containing its long jump", () => {
  assert.deepEqual(playbackPrefetchOffsets(0, 500, 900), [128, 384]);
  assert.deepEqual(playbackPrefetchOffsets(384, 500, 900), [512]);
  assert.deepEqual(playbackPrefetchOffsets(768, "wait", 900), [896]);
});

test("a cached live tail needs a refresh when events are appended before sealing", () => {
  const events = Array.from({length: pageSize}, () => ({action: "visit"}));
  const fullPage = readEventPage({offset: 0, total: 130, events}, 0, 130, true);
  const tail = readEventPage({offset: 128, total: 130, events: events.slice(0, 2)}, 128, 130, true);
  assert.equal(eventPageCovers(fullPage, 131), true);
  assert.equal(eventPageCovers(tail, 130), true);
  assert.equal(eventPageCovers(tail, 131), false);
});
