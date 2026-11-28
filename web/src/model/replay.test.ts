import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { loadStepView, loadTimeline, previewFrame, previewStep } from "./replay.ts";
import { pickRegion } from "../geometry/regionPicking.ts";
import { buildDisplayTree, pickDisplayLeaf, visibleProxies } from "../geometry/visibleLod.ts";

const example = (name: string) =>
  JSON.parse(readFileSync(new URL(`../../../examples/m1/${name}.json`, import.meta.url), "utf8"));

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

test("only suppress interior drawing for a certified solid with a stored exterior", () => {
  const certified = { closed_mesh: true, occupancy_semantics: "solid_volume",
    solid_topology: { volume_classifiable: true }, surface_evidence: { candidate_coverage: "conservative" } };
  for (const [properties, hasExterior, hidden] of [
    [certified, true, true], [certified, false, false], [{}, true, false],
    [{...certified, solid_topology: { volume_classifiable: false }}, true, false],
    [{...certified, occupancy_semantics: "observed_surface"}, true, false],
  ] as const) {
    const nodes = [{ depth: 1, morton: 0, state: "solid" }];
    if (hasExterior) nodes.push({ depth: 1, morton: 1, state: "boundary" });
    const frame = loadStepView({
      branch: "main", step: 0, world_version: 0, selection: [], entry: null,
      world: { format_version: 2, version: 0, parent_version: null, unit: "m", up_axis: "Z", cell_size_m: .5,
        entities: [{ id: "part", geometry_version: 0, local_cell: [0,0,0], translation_m: [0,0,0],
          geometry_ref: "asset", local_bounds_m: {min: [0,0,0], max: [1,1,1]} }] },
      geometry_assets: { asset: { parts: [{ ...properties, part_id: "part",
        octree: { origin_m: [0,0,0], cell_size_m: .5, root_size_m: 1, nodes } }] } },
    }).frame;
    assert.equal(!!frame.cubes[0].interior, hidden);
    assert.equal(frame.cubes.length, nodes.length);
    if (hasExterior) assert.equal(frame.cubes[1].interior, undefined);
  }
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

test("moving a selected assembly animates its descendants once and preserves their local offsets", () => {
  const group = { id: "cabinet", kind: "assembly", translation_m: [1, 0, 0],
    local_cell: [0, 0, 0], geometry_version: 0 };
  const door = { ...group, id: "door", parent_id: "cabinet", translation_m: [-1, 2, 0] };
  const handle = { id: "handle", parent_id: "door", translation_m: [3, 0, 0],
    local_cell: [1, 0, 0], geometry_version: 0 };
  const moved = { ...group, translation_m: [1, 0, 4] };
  const archive = example("three_steps");
  Object.assign(archive.initial_world, { format_version: 3, cell_size_m: .25, entities: [handle, group, door] });
  archive.steps = [{ step: 1, parent_step: null, tool: "translate", args: {}, source_message: "move",
    version_before: 0, version_after: 1, hit_ids: ["cabinet"], selection_before: [], selection_after: ["cabinet"],
    status: "ok", changes: [{ before: group, after: moved }] }];
  const timeline = loadTimeline(archive);
  const frame = timeline.frames[1];
  assert.equal(frame.cubes.length, 1);
  assert.equal(frame.cubes[0].selected, true);
  assert.deepEqual(frame.cubes[0].corner, [3.25, 2, 4]);
  assert.deepEqual(frame.entities?.find(node => node.id === "door")?.world_translation_m, [0, 2, 4]);
  const preview = previewFrame(timeline, 1, .5);
  assert.deepEqual(preview.cubes[0].corner, [3.25, 2, 2]);
  assert.deepEqual(preview.ghosts, [{ corner: [3.25, 2, 0], size: .25 }]);
  archive.initial_world.entities[1] = { ...group, parent_id: "handle" };
  assert.throws(() => loadTimeline(archive), /装配/);
});

test("quarter-turns compose through assemblies for replay, region picking and subsequent moves", () => {
  const room = { id: "room", kind: "assembly", geometry_version: 0, local_cell: [0, 0, 0],
    translation_m: [10, 20, 30] };
  const turned = { ...room, geometry_version: 1, rotation_axes: [-2, 1, 3] };
  const moved = { ...turned, geometry_version: 2, translation_m: [16, 20, 30] };
  const bounds = { min: [1, 2, 3], max: [5, 6, 7] };
  const model = { id: "chair", geometry_version: 0, local_cell: [0, 0, 0], parent_id: "room",
    translation_m: [2, 3, 4], rotation_axes: [1, 3, -2], geometry_ref: "chair-asset", local_bounds_m: bounds };
  const cube = { id: "cube", geometry_version: 0, local_cell: [2, -1, 0], parent_id: "room", translation_m: [0, 0, 0] };
  const archive = example("three_steps");
  Object.assign(archive.initial_world, { format_version: 4, cell_size_m: .25, entities: [model, room, cube] });
  archive.geometry_assets = { "chair-asset": { parts: [{ part_id: "leg", bounds_m: bounds, octree: {
    origin_m: [1, 2, 3], cell_size_m: 1, root_size_m: 4, nodes: [{ depth: 2, morton: 9, state: "solid" }],
  } }] } };
  archive.steps = [{ step: 1, parent_step: null, tool: "geometry-rotate", args: {}, source_message: "turn",
    version_before: 0, version_after: 1, hit_ids: ["room"], selection_before: [], selection_after: ["room"],
    status: "ok", changes: [{ before: room, after: turned }] },
  { step: 2, parent_step: 1, tool: "translate", args: {}, source_message: "move",
    version_before: 1, version_after: 2, hit_ids: ["room"], selection_before: ["room"], selection_after: ["room"],
    status: "ok", changes: [{ before: turned, after: moved }] }];
  const timeline = loadTimeline(archive);
  const frame = timeline.frames[1];
  const chair = frame.entities!.find(e => e.id === "chair")!;
  assert.deepEqual(chair.world_rotation_axes, [-3, 1, -2]);
  assert.deepEqual(chair.world_translation_m, [7, 22, 34]);
  assert.deepEqual(chair.part_bounds_m?.leg, bounds);
  assert.deepEqual(frame.cubes.find(c => c.id === "cube")?.corner, [10, 20.5, 30]);
  const leaf = frame.cubes.find(c => c.partId === "leg")!;
  assert.deepEqual(leaf.corner, [3, 26, 31]);
  assert.deepEqual(pickRegion(leaf, .25, 1), { entity_id: "chair", part_id: "leg", depth: 1, morton: 1,
    world_bounds_m: { min: [2, 25, 30], max: [4, 27, 32] } });
  assert.deepEqual(pickRegion(leaf, .25, 0).world_bounds_m, { min: [0, 23, 28], max: [4, 27, 32] });
  assert.deepEqual(frame.geometryBounds?.chair, { min: [0, 23, 28], max: [4, 27, 32] });
  assert.deepEqual(previewFrame(timeline, 2, .5).cubes.find(c => c.partId === "leg")?.corner, [6, 26, 31]);
  archive.steps[1].changes[0].before = { ...turned, rotation_axes: [1, 2, 3] };
  assert.throws(() => loadTimeline(archive), /实体起始状态/);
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

test("scrubbing a rotation follows the signed circular path about a nonzero pivot", () => {
  const archive = example("three_steps");
  const cube = {id: "cube", geometry_version: 0, local_cell: [0,0,0], translation_m: [3,4,0]};
  Object.assign(archive.initial_world, { entities: [cube], cell_size_m: 1 });
  archive.steps = [{ step: 1, parent_step: null, tool: "geometry-rotate",
    args: {ids: ["cube"], axis: [0,0,2], angle_deg: 270, pivot_m: [2,4,0]}, source_message: "turn",
    version_before: 0, version_after: 1, hit_ids: ["cube"], selection_before: [], selection_after: [],
    status: "ok", changes: [{ before: cube, after: { ...cube, translation_m: [2,3,0], rotation_axes: [2,-1,3] } }] }];
  const timeline = loadTimeline(archive);
  assert.ok(timeline.steps[0].animated);
  assert.deepEqual(previewFrame(timeline, 1, 0).cubes[0].corner, [3,4,0]);
  const midway = previewFrame(timeline, 1, 1/3).cubes[0];
  assert.ok(midway.corner.every((v,i) => Math.abs(v - [1,5,0][i]) < 1e-12));
  assert.deepEqual(previewFrame(timeline, 1, 1).cubes, timeline.frames[1].cubes);
});

test("a full pivot turn replays the selected assembly even with identical stored endpoints", () => {
  const archive = example("three_steps");
  const assembly = {id: "group", kind: "assembly", geometry_version: 0, local_cell: [0,0,0], translation_m: [2,4,0]};
  const member = {id: "cube", parent_id: "group", geometry_version: 0, local_cell: [0,0,0], translation_m: [1,0,0]};
  const fixed = {id: "fixed", geometry_version: 0, local_cell: [0,0,0], translation_m: [7,0,0]};
  Object.assign(archive.initial_world, {format_version: 3, entities: [assembly, member, fixed], cell_size_m: 1});
  archive.steps = [{step: 1, parent_step: null, tool: "geometry-rotate",
    args: {ids: ["group"], axis: "z", angle_deg: -360, pivot_m: [2,4,1000000]}, source_message: "full turn",
    version_before: 0, version_after: 0, hit_ids: ["group"], selection_before: [], selection_after: [],
    status: "ok", changes: []}];
  const timeline = loadTimeline(archive);
  assert.ok(timeline.steps[0].animated);
  const quarter = previewFrame(timeline, 1, .25).cubes;
  const memberPose = quarter.find(cube => cube.id === "cube")!.worldPose!;
  assert.ok(memberPose.translation.every((v,i) => Math.abs(v - [2,3,0][i]) < 1e-12));
  assert.deepEqual(quarter.find(cube => cube.id === "fixed")!.corner, [7,0,0]);
  assert.deepEqual(previewFrame(timeline, 1, 1).cubes, timeline.frames[0].cubes);
});

test("tilted octree cells aggregate in local space and rays miss empty corners of the world AABB", () => {
  const c = Math.SQRT1_2;
  const rotation = [[c, -c, 0], [c, c, 0], [0, 0, 1]];
  const archive = example("three_steps");
  archive.steps = [];
  Object.assign(archive.initial_world, { format_version: 5, entities: [
    {id: "room", kind: "assembly", local_cell: [0, 0, 0], geometry_version: 0,
      rotation_axes: rotation, translation_m: [10, 20, 30]},
    {id: "model", parent_id: "room", local_cell: [0, 0, 0], geometry_version: 0, geometry_ref: "test",
      rotation_axes: [1, 3, -2], translation_m: [Math.SQRT2, 0, 0], local_bounds_m: {min: [0, 0, 0], max: [2, 2, 2]}},
  ] });
  archive.geometry_assets = { test: { parts: [{ part_id: "part", octree: {
    origin_m: [0, 0, 0], cell_size_m: 1, root_size_m: 2,
    nodes: Array.from({length: 8}, (_, morton) => ({depth: 1, morton, state: "solid"})),
  } }] } };
  const frame = loadTimeline(archive).frames[0];
  const root = pickRegion(frame.cubes[1], 1, 0);
  assert.deepEqual(root.world_bounds_m, {min: [11 - 2*c, 21, 28], max: [11 + 2*c, 21 + 4*c, 30]});
  assert.deepEqual(root.outline?.min, [0, 0, 0]);
  assert.deepEqual(root.outline?.max, [2, 2, 2]);
  const leaf = frame.cubes[0];
  assert.deepEqual(leaf.corner, [11 - c, 21, 29]);
  const tree = buildDisplayTree(frame.cubes, 1);
  const proxies = visibleProxies(tree, 1, () => true);
  assert.equal(proxies.length, 1);
  assert.equal(proxies[0].ids.length, 8);
  assert.deepEqual(proxies[0].pose?.axes, root.outline?.pose?.axes);
  assert.equal(pickDisplayLeaf(tree, [11 - 2*c + .01, 21 + .01, 35], [0, 0, -1]), null);
  assert.equal(pickDisplayLeaf(tree, [11 - c/2, 21 + c, 35], [0, 0, -1]), leaf.id);
  archive.initial_world.entities[0].rotation_axes[0] = [1, 1, 0];
  assert.throws(() => loadTimeline(archive), /正交/);
});
