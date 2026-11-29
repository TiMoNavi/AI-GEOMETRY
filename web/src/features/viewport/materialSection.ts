import * as THREE from "three";
import { clip, type VoxelPart } from "../../geometry/surfaceVoxels.ts";
import { matrix, rotate, transpose, type Vec3 } from "../../geometry/pose.ts";
import type { Cube } from "../../model/replay.ts";
import type { MaterialView, SurfacePatch } from "../../model/visualization";

export type StoredLeaf = Cube & Required<Pick<Cube, "localCorner" | "size" | "cellAddress" | "worldPose">>;
export function isStoredLeaf(c: Cube): c is StoredLeaf {
  return !!(c.localCorner && c.cellAddress && c.size && c.worldPose);
}

const unit = new THREE.Vector3();
const corners = Array.from({length: 8}, (_, i) => new THREE.Vector3(i & 1, i >> 1 & 1, i >> 2 & 1));
const edges = corners.flatMap((_, i) => [1, 2, 4].filter(bit => !(i & bit)).map(bit => [i, i | bit]));
const pos = (values: ArrayLike<number>) => new THREE.BufferGeometry().setAttribute("position",
  new THREE.Float32BufferAttribute(values, 3));

// Intersect the actual leaf cube with the section plane, including tilted cuts.
function polygonAt(plane: THREE.Plane, cell: StoredLeaf) {
  const {normal} = plane;
  const epsilon = cell.size * 1e-8;
  const radius = (Math.abs(normal.x) + Math.abs(normal.y) + Math.abs(normal.z)) * cell.size / 2;
  const distance = plane.distanceToPoint(unit.fromArray(cell.localCorner).addScalar(cell.size / 2));
  // Assign a coincident grid face to one side only.
  if (distance - radius >= -epsilon || distance + radius < -epsilon) return [];
  const low = new THREE.Vector3(...cell.localCorner);
  const vertices = corners.map(p => p.clone().multiplyScalar(cell.size).add(low));
  const distances = vertices.map(p => plane.distanceToPoint(p));
  const points = vertices.filter((_, i) => Math.abs(distances[i]) <= epsilon);
  for (const [a, b] of edges) {
    const da = distances[a], db = distances[b];
    if ((da > epsilon && db < -epsilon) || (db > epsilon && da < -epsilon))
      points.push(vertices[a].clone().lerp(vertices[b], da / (da - db)));
  }
  if (points.length < 3) return [];
  const center = points.reduce((sum, p) => sum.add(p), new THREE.Vector3()).divideScalar(points.length);
  const u = points[0].clone().sub(center).normalize(), v = plane.normal.clone().cross(u);
  const angle = (p: THREE.Vector3) => Math.atan2(unit.copy(p).sub(center).dot(v), unit.dot(u));
  return points.sort((a,b) => angle(a) - angle(b));
}

export function cellPatches(cell: StoredLeaf, source: VoxelPart): SurfacePatch[] {
  if (!source.indexedOrder || !cell.surfaceRefs) return [];
  const patches: SurfacePatch[] = [];
  for (const face of cell.surfaceRefs) {
    const i = face * 9, t = source.triangles;
    if (!Number.isSafeInteger(face) || face < 0 || i + 8 >= t.length) continue;
    let vertices: Vec3[] = [[t[i],t[i+1],t[i+2]], [t[i+3],t[i+4],t[i+5]], [t[i+6],t[i+7],t[i+8]]];
    for (let axis = 0; axis < 3 && vertices.length; axis++) {
      const low = cell.localCorner[axis];
      vertices = clip(clip(vertices, axis, low, true), axis, low + cell.size, false);
    }
    if (vertices.length) patches.push({face_id: face, vertices_m: vertices, dimension: Math.min(2, vertices.length - 1)});
  }
  return patches;
}

function drawPatches(group: THREE.Group, patches: SurfacePatch[]) {
  const faces: number[] = [], lines: number[] = [], dots: number[] = [];
  for (const {vertices_m: vertices, dimension} of patches) {
    if (dimension === 0) { dots.push(...vertices[0]); continue; }
    if (dimension === 1) { lines.push(...vertices[0], ...vertices[vertices.length - 1]); continue; }
    for (let i = 2; i < vertices.length; i++) faces.push(...vertices[0], ...vertices[i-1], ...vertices[i]);
    vertices.forEach((p, i) => lines.push(...p, ...vertices[(i+1) % vertices.length]));
  }
  if (faces.length) group.add(new THREE.Mesh(pos(faces), new THREE.MeshBasicMaterial({
    color: 0x59bfb1, side: THREE.DoubleSide, polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1})));
  if (lines.length) group.add(new THREE.LineSegments(pos(lines), new THREE.LineBasicMaterial({color: 0x225852})));
  if (dots.length) group.add(new THREE.Points(pos(dots), new THREE.PointsMaterial({
    color: 0x59bfb1, size: 4, sizeAttenuation: false})));
}

type CellBox = Pick<StoredLeaf, "localCorner" | "size">;
function boxLines(cells: CellBox[], color: number) {
  const lines: number[] = [], distances: number[] = [];
  for (const cell of cells) {
    const low = new THREE.Vector3(...cell.localCorner);
    for (const [a,b] of edges) {
      for (const i of [a,b]) lines.push(...unit.copy(corners[i]).multiplyScalar(cell.size).add(low).toArray());
      distances.push(0, 6); // Six periods per edge, independent of stored leaf size.
    }
  }
  return new THREE.LineSegments(pos(lines).setAttribute("lineDistance", new THREE.Float32BufferAttribute(distances, 1)),
    new THREE.LineDashedMaterial({color, dashSize: .58, gapSize: .42}));
}

export function leafDetail(cell: CellBox, patches: SurfacePatch[]) {
  const group = new THREE.Group();
  group.userData.hideGround = true;
  // Keep the GPU coordinates small when a tiny cell is far from the asset origin.
  const {localCorner: low, size} = cell;
  drawPatches(group, patches.map(p => ({...p, vertices_m: p.vertices_m.map(
    ([x,y,z]): Vec3 => [x-low[0], y-low[1], z-low[2]])})));
  group.add(boxLines([{localCorner:[0,0,0], size}], 0xe9ae55));
  group.userData.viewFrom = [6,-8,6];
  return group;
}

function addCap(group: THREE.Group, source: VoxelPart) {
  const points: number[] = [];
  for (const face of source.capFaces ?? []) {
    for (let k = face*9; k < face*9+9; k++) points.push(source.triangles[k]);
  }
  if (!points.length) return;
  const geom = pos(points);
  group.add(new THREE.Mesh(geom, new THREE.MeshBasicMaterial({color: 0x91c9ba, side: THREE.DoubleSide,
    polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1})));
  // Only exterior edges of the coplanar cap survive EdgesGeometry.
  group.add(new THREE.LineSegments(new THREE.EdgesGeometry(geom), new THREE.LineBasicMaterial({color: 0xe2a659})));
}

export function materialSection(cells: StoredLeaf[], source: VoxelPart | undefined, view: MaterialView) {
  const root = new THREE.Group(), local = new THREE.Group();
  root.add(local);
  root.userData.hideGround = true;
  const bounds = new THREE.Box3();
  for (const c of cells) {
    bounds.expandByPoint(unit.fromArray(c.localCorner));
    bounds.expandByPoint(unit.addScalar(c.size));
  }
  const pose = cells[0].worldPose, [a,b,c] = matrix(pose.axes);
  local.matrix.set(...a,pose.translation[0], ...b,pose.translation[1], ...c,pose.translation[2], 0,0,0,1);
  local.matrixAutoUpdate = false;
  root.userData.framingKey = JSON.stringify([view.entity, view.part, view.kind, "normal" in view && view.normal]);
  const point = bounds.getCenter(new THREE.Vector3());
  const normal = new THREE.Vector3(0,-1,0);
  const recordedLeaf = view.kind === "leaf" ? cells.find(cell =>
    cell.cellAddress.depth === view.depth && cell.cellAddress.morton === view.morton) : undefined;
  if (view.kind === "section") {
    point.fromArray(view.point);
    normal.fromArray(view.normal);
    if (view.space === "world") {
      const inverse = transpose(matrix(pose.axes));
      point.sub(new THREE.Vector3(...pose.translation));
      point.fromArray(rotate(inverse, point.toArray()));
      normal.fromArray(rotate(inverse, normal.toArray()));
    }
  } else if (recordedLeaf) point.fromArray(recordedLeaf.localCorner).addScalar(recordedLeaf.size / 2);
  normal.normalize();
  const direction = new THREE.Vector3(...rotate(pose.axes, normal.toArray()));
  const tangent = new THREE.Vector3(0,0,1);
  if (Math.abs(direction.z) > .8) tangent.set(0,-1,0);
  tangent.addScaledVector(direction,-direction.dot(tangent)).normalize();
  root.userData.viewFrom = direction.clone().multiplyScalar(8).addScaledVector(tangent,4.8)
    .addScaledVector(direction.clone().cross(tangent),-3.8).toArray();
  const plane = new THREE.Plane().setFromNormalAndCoplanarPoint(normal, point);
  const cut = view.kind === "cut";
  if (source) {
    const geometry = pos(source.triangles);
    if (cut && source.capFaces?.length) {
      const caps = new Set(source.capFaces);
      const retained: number[] = [];
      for (let i = 0; i < source.triangles.length / 3; i += 3)
        if (!caps.has(i / 3)) retained.push(i, i+1, i+2);
      geometry.setIndex(retained);
    }
    geometry.computeVertexNormals();
    const shell = new THREE.Mesh(geometry, new THREE.MeshLambertMaterial({color: cut ? 0x97b7b7 : 0x9cc9ce,
      transparent: !cut, opacity: cut ? 1 : .28, depthWrite: cut, side: THREE.FrontSide}));
    local.add(shell);
    if (cut) addCap(local, source);
  }
  const solids: number[] = [], colors: number[] = [], solidEdges: number[] = [];
  const solidWidths = new Set<number>(), boundary: StoredLeaf[] = [];
  const largest = cells.reduce((n, cell) => Math.max(n, cell.size), 0);
  for (const cell of cut ? [] : cells) {
    const polygon = polygonAt(plane, cell);
    if (!polygon.length) continue;
    if (cell.boundary) { boundary.push(cell); continue; }
    solidWidths.add(cell.size);
    const color = new THREE.Color(0x438e86).lerp(new THREE.Color(0xb8daca),
      Math.min(1, Math.log2(largest / cell.size) / 4));
    for (let j = 2; j < polygon.length; j++) for (const p of [polygon[0],polygon[j-1],polygon[j]]) {
      solids.push(...p.toArray()); colors.push(color.r,color.g,color.b);
    }
    polygon.forEach((p,i) => solidEdges.push(...p.toArray(), ...polygon[(i+1)%polygon.length].toArray()));
  }
  if (solids.length) {
    local.add(new THREE.Mesh(pos(solids).setAttribute("color",new THREE.Float32BufferAttribute(colors,3)),
      new THREE.MeshBasicMaterial({vertexColors:true,side:THREE.DoubleSide,polygonOffset:true,polygonOffsetFactor:1,polygonOffsetUnits:1})));
    local.add(new THREE.LineSegments(pos(solidEdges),new THREE.LineBasicMaterial({color:0x275950})));
  }
  const patches = new Map<string,SurfacePatch[]>();
  let selection: ReturnType<typeof boxLines> | undefined;
  if (boundary.length) {
    selection = boxLines([{localCorner:[0,0,0], size:1}], 0xfff4cd);
    selection.position.fromArray(boundary[0].localCorner);
    selection.scale.setScalar(boundary[0].size);
    selection.visible = false;
    selection.material.depthTest = false;
    selection.material.transparent = true;
    selection.renderOrder = 3;
    local.add(selection);
    local.add(boxLines(boundary,0xecac54));
    if (source || (view.kind === "leaf" && view.patches)) {
      for (const cell of boundary) {
        if (cell === recordedLeaf && view.kind === "leaf" && view.patches) patches.set(cell.id,view.patches);
        else if (source) patches.set(cell.id,cellPatches(cell,source));
      }
      drawPatches(local,Array.from(patches.values()).flat());
    }
    const picks = new THREE.InstancedMesh(new THREE.BoxGeometry(1,1,1),new THREE.MeshBasicMaterial({visible:false}),boundary.length);
    const transform = new THREE.Matrix4();
    boundary.forEach((cell,i) => picks.setMatrixAt(i,transform.makeScale(cell.size,cell.size,cell.size)
      .setPosition(unit.fromArray(cell.localCorner).addScalar(cell.size/2))));
    picks.userData.cellIds = boundary.map(cell => cell.id);
    local.add(picks);
  }
  if (view.kind === "cut") {
    const outward = new THREE.Vector3(...rotate(pose.axes, view.normal)).normalize()
      .multiplyScalar(view.side === "positive" ? -1 : 1);
    const side = new THREE.Vector3(.45,-1,.15);
    if (Math.abs(side.clone().normalize().dot(outward)) > .9) side.set(0,0,1);
    side.addScaledVector(outward,-side.dot(outward)).normalize();
    root.userData.viewFrom = side.clone().multiplyScalar(10).addScaledVector(outward,-1.6).toArray();
    root.userData.orbitTo = side.multiplyScalar(7).addScaledVector(outward,6).toArray();
  }
  root.updateMatrixWorld(true);
  return {root, boundary, solidWidths, recordedLeaf, patches, select(cell?: StoredLeaf) {
    if (!selection) return;
    selection.visible = !!cell;
    if (cell) {
      selection.position.fromArray(cell.localCorner);
      selection.scale.setScalar(cell.size);
    }
  }};
}

export function disposeSection(root: THREE.Group) {
  root.traverse(object => {
    if (!(object instanceof THREE.Mesh || object instanceof THREE.LineSegments || object instanceof THREE.Points)) return;
    object.geometry.dispose();
    for (const material of Array.isArray(object.material) ? object.material : [object.material]) material.dispose();
    if (object instanceof THREE.InstancedMesh) object.dispose();
  });
}
