export interface VoxelPart {
  key: string;
  triangles: Float64Array;
  origin: [number, number, number];
  rootSize?: number;
  focusPoint?: [number, number, number];
  indexedOrder?: boolean;
  capFaces?: number[];
}

type Point = [number, number, number];
type Run = [number, number];
type Block = [number, number, number, number, number, number];
type Rows = Map<number, Map<number, Run[]>>;
type Detail = { min: Point; max: Point; width: number; cellCount: number; firstBox: number };

// Budgets count clipped rows and drawn boxes. Long contiguous walls can cover
// millions of grid cells while requiring only a few boxes.
const workBudget = 3_000_000;
const boxBudget = 160_000;

export function clip(poly: Point[], axis: number, plane: number, keepAbove: boolean): Point[] {
  const out: Point[] = [];
  let previous = poly[poly.length - 1];
  for (const current of poly) {
    const a = previous[axis] - plane, b = current[axis] - plane;
    if ((a < 0 && b > 0) || (a > 0 && b < 0)) {
      const fraction = a / (a - b);
      const p: Point = [previous[0] + fraction * (current[0] - previous[0]),
        previous[1] + fraction * (current[1] - previous[1]), previous[2] + fraction * (current[2] - previous[2])];
      p[axis] = plane;
      out.push(p);
    }
    if (keepAbove ? b >= 0 : b <= 0) out.push(current);
    previous = current;
  }
  return out;
}

function cellRange(poly: Point[], axis: number): Run {
  let low = Infinity, high = -Infinity;
  for (const point of poly) {
    low = Math.min(low, point[axis]);
    high = Math.max(high, point[axis]);
  }
  return [Math.floor(low), Math.floor(high)];
}

// Put the longest dimension along a run. For long walls this avoids testing
// individual cells across the wall's entire length.
function scanAxes(part: VoxelPart): Point {
  const lo = [Infinity, Infinity, Infinity], hi = [-Infinity, -Infinity, -Infinity];
  for (let i = 0; i < part.triangles.length; i += 3) {
    for (let axis = 0; axis < 3; axis++) {
      const value = part.triangles[i + axis];
      if (!Number.isFinite(value)) throw new Error("源面顶点坐标必须有限。");
      lo[axis] = Math.min(lo[axis], value);
      hi[axis] = Math.max(hi[axis], value);
    }
  }
  return [0, 1, 2].sort((a, b) => (hi[b] - lo[b]) - (hi[a] - lo[a])) as Point;
}

function rasterize(part: VoxelPart, axis: Point, width: number, maxWork: number) {
  const layers: Rows = new Map();
  let work = 0;
  // Each triangle intersects at least one row per crossed Y slab and Z slab.
  // Reject hopeless fine levels before allocating millions of partial runs.
  let lowerBound = 0;
  for (let face = 0; face < part.triangles.length; face += 9) {
    let rows = 1;
    for (const a of [axis[1], axis[2]]) {
      const u = part.triangles[face + a], v = part.triangles[face + 3 + a], w = part.triangles[face + 6 + a];
      const low = Math.floor((Math.min(u, v, w) - part.origin[a]) / width);
      const high = Math.floor((Math.max(u, v, w) - part.origin[a]) / width);
      rows = Math.max(rows, high - low + 1);
    }
    lowerBound += rows;
    if (lowerBound > maxWork) return null;
  }
  for (let face = 0; face < part.triangles.length; face += 9) {
    const tri: Point[] = [];
    for (let i = 0; i < 3; i++) {
      const p = axis.map(a => (part.triangles[face + 3 * i + a] - part.origin[a]) / width) as Point;
      if (!p.every(x => Number.isSafeInteger(Math.floor(x)))) return null;
      tri.push(p);
    }
    const [z0, z1] = cellRange(tri, 2);
    if (z1 - z0 + 1 > maxWork - work) return null;
    for (let z = z0; z <= z1; z++) {
      const slab = z0 === z1 ? tri : clip(clip(tri, 2, z, true), 2, z + 1, false);
      const [y0, y1] = cellRange(slab, 1);
      if (y1 - y0 + 1 > maxWork - work) return null;
      let rows = layers.get(z);
      if (!rows) { rows = new Map(); layers.set(z, rows); }
      for (let y = y0; y <= y1; y++) {
        work++;
        const stripe = y0 === y1 ? slab : clip(clip(slab, 1, y, true), 1, y + 1, false);
        if (!stripe.length) continue;
        const run = cellRange(stripe, 0);
        const row = rows.get(y);
        if (row) row.push(run);
        else rows.set(y, [run]);
      }
    }
  }
  return { layers, work };
}

function solidBox(part: VoxelPart, axis: Point): [Point, Point] | null {
  if (part.triangles.length !== 12 * 9) return null;
  const corners = Array.from({ length: 36 }, (_, i) => axis.map(a => part.triangles[i * 3 + a]) as Point);
  const lo = [0, 1, 2].map(a => Math.min(...corners.map(p => p[a]))) as Point;
  const hi = [0, 1, 2].map(a => Math.max(...corners.map(p => p[a]))) as Point;
  if (lo.some((n, a) => n === hi[a])) return null;
  const faces = new Map<number, number[]>();
  for (let i = 0; i < corners.length; i += 3) {
    const ids = [];
    for (const corner of corners.slice(i, i + 3)) {
      if (corner.some((n, a) => n !== lo[a] && n !== hi[a])) return null;
      ids.push(corner.reduce((bits, n, a) => bits | (Number(n === hi[a]) << a), 0));
    }
    if (new Set(ids).size !== 3) return null;
    const constant = ~(ids[0] ^ ids[1] | ids[0] ^ ids[2]) & 7;
    if (!constant || (constant & (constant - 1))) return null;
    const face = 2 * constant + Number((ids[0] & constant) !== 0);
    let triangles = faces.get(face);
    if (!triangles) { triangles = []; faces.set(face, triangles); }
    triangles.push(ids.reduce((mask, id) => mask | (1 << id), 0));
  }
  if (faces.size !== 6) return null;
  for (const triangles of faces.values()) {
    if (triangles.length !== 2) return null;
    // The two triangles tile a rectangle exactly when their common edge is a diagonal.
    const shared = triangles[0] & triangles[1];
    const edge = Array.from({length: 8}, (_, bit) => bit).filter(bit => shared & (1 << bit));
    if (edge.length !== 2 || ![3, 5, 6].includes(edge[0] ^ edge[1])) return null;
  }
  return [lo, hi];
}

function boxBoundary(bounds: [Point, Point], axes: Point, origin: Point, width: number) {
  const low = bounds[0].map((v, i) => Math.floor((v - origin[axes[i]]) / width)) as Point;
  const high = bounds[1].map((v, i) => Math.floor((v - origin[axes[i]]) / width)) as Point;
  const values: number[] = [];
  let cellCount = 0;
  for (let a = 0; a < 3; a++) {
    if (low.some((v, i) => v > high[i])) break;
    for (const face of new Set([low[a], high[a]])) {
      const min: Point = [0, 0, 0], size: Point = [0, 0, 0];
      let cells = 1;
      for (let i = 0; i < 3; i++) {
        const n = i === a ? 1 : high[i] - low[i] + 1;
        min[axes[i]] = origin[axes[i]] + (i === a ? face : low[i]) * width;
        size[axes[i]] = n * width;
        cells *= n;
      }
      values.push(...min, ...size);
      cellCount += cells;
    }
    low[a]++; high[a]--;
  }
  return { boxes: Float32Array.from(values), cellCount };
}

function mergeRuns(runs: Run[]) {
  runs.sort((a, b) => a[0] - b[0]);
  const merged: Run[] = [];
  for (const run of runs) {
    const last = merged[merged.length - 1];
    if (last && run[0] <= last[1] + 1) last[1] = Math.max(last[1], run[1]);
    else merged.push(run);
  }
  return merged;
}

// Join exactly equal contiguous runs into rectangles, then equal rectangles
// into boxes. Every resulting box covers just the original touched cells.
function pack(layers: Rows, axis: Point, origin: Point, width: number, maxBoxes: number) {
  const values: number[] = [];
  let cellCount = 0;
  let active = new Map<string, Block>();
  function emit(block: Block) {
    const min: Point = [0, 0, 0], extent: Point = [0, 0, 0];
    for (let i = 0; i < 3; i++) {
      min[axis[i]] = origin[axis[i]] + block[i] * width;
      extent[axis[i]] = (block[i + 3] - block[i] + 1) * width;
    }
    values.push(...min, ...extent);
  }
  for (const z of [...layers.keys()].sort((a, b) => a - b)) {
    const rectangles: Block[] = [];
    const rows = layers.get(z)!;
    let previous = new Map<string, Block>();
    for (const y of [...rows.keys()].sort((a, b) => a - b)) {
      const next = new Map<string, Block>();
      for (const [low, high] of mergeRuns(rows.get(y)!)) {
        cellCount += high - low + 1;
        const key = low + "/" + high;
        let rect = previous.get(key);
        if (rect && rect[4] === y - 1) rect[4] = y;
        else { rect = [low, y, z, high, y, z]; rectangles.push(rect); }
        next.set(key, rect);
      }
      previous = next;
    }
    const next = new Map<string, Block>();
    for (const rect of rectangles) {
      const key = [rect[0], rect[1], rect[3], rect[4]].join("/");
      const prior = active.get(key);
      if (prior && prior[5] === z - 1) {
        prior[5] = z; next.set(key, prior); active.delete(key);
      } else next.set(key, rect);
    }
    if (values.length / 6 + active.size + next.size > maxBoxes) return null;
    for (const block of active.values()) emit(block);
    active = next;
  }
  for (const block of active.values()) emit(block);
  return { boxes: Float32Array.from(values), cellCount };
}

function focusOnSurface(part: VoxelPart): Point {
  const t = part.triangles, focus = part.focusPoint;
  let best = -Infinity, index = 0;
  for (let i = 0; i < t.length; i += 3) {
    const value = focus ? -((t[i] - focus[0])**2 + (t[i+1] - focus[1])**2 + (t[i+2] - focus[2])**2)
      : t[i] - t[i+1] + t[i+2];
    if (value > best) { best = value; index = i; }
  }
  return [t[index], t[index+1], t[index+2]];
}

function clipPart(part: VoxelPart, low: Point, high: Point) {
  const faces: number[] = [], t = part.triangles;
  for (let i = 0; i < t.length; i += 9) {
    if (low.some((x, a) => Math.max(t[i+a], t[i+a+3], t[i+a+6]) < x ||
        Math.min(t[i+a], t[i+a+3], t[i+a+6]) >= high[a])) continue;
    let poly: Point[] = [[t[i], t[i+1], t[i+2]], [t[i+3], t[i+4], t[i+5]], [t[i+6], t[i+7], t[i+8]]];
    for (let a = 0; a < 3 && poly.length; a++) poly = clip(clip(poly, a, low[a], true), a, high[a], false);
    if (!poly.length) continue;
    if (poly.length < 3) faces.push(...poly[0], ...poly[poly.length-1], ...poly[0]);
    for (let j = 2; j < poly.length; j++) faces.push(...poly[0], ...poly[j-1], ...poly[j]);
  }
  return { ...part, triangles: Float64Array.from(faces) };
}

function cropRows(layers: Rows, low: Point, high: Point): Rows {
  const kept: Rows = new Map();
  for (const [z, layer] of layers) {
    if (z < low[2] || z >= high[2]) continue;
    const rows = new Map<number, Run[]>();
    for (const [y, runs] of layer) {
      if (y < low[1] || y >= high[1]) continue;
      const row = runs.filter(([a,b]) => b >= low[0] && a < high[0])
        .map(([a,b]): Run => [Math.max(a, low[0]), Math.min(b, high[0]-1)]);
      if (row.length) rows.set(y, row);
    }
    if (rows.size) kept.set(z, rows);
  }
  return kept;
}

function replaceRows(layers: Rows, low: Point, high: Point): Rows {
  const outside = new Map(layers);
  for (const [z, source] of layers) {
    if (z < low[2] || z >= high[2]) continue;
    const rows = new Map(source);
    for (const [y, runs] of source) {
      if (y < low[1] || y >= high[1]) continue;
      const row: Run[] = [];
      for (const [a,b] of runs) {
        if (a < low[0]) row.push([a,Math.min(b,low[0]-1)]);
        if (b >= high[0]) row.push([Math.max(a,high[0]),b]);
      }
      rows.set(y,row);
    }
    outside.set(z,rows);
  }
  return outside;
}

function refinePatch(part: VoxelPart, axes: Point, coarse: Rows, width: number, target: number, maxBoxes: number) {
  const ratio = Math.round(width / target), focus = focusOnSurface(part);
  const center = axes.map(a => Math.floor((focus[a] - part.origin[a]) / width));
  for (let span = Math.max(1, Math.floor(128 / ratio)); span >= 1; span = Math.floor(span / 2)) {
    const low = center.map(n => n - Math.floor(span/2)) as Point;
    const high = low.map(n => n+span) as Point;
    const min = [...part.origin] as Point, max = [...part.origin] as Point;
    for (let i = 0; i < 3; i++) {
      min[axes[i]] += low[i] * width; max[axes[i]] += high[i] * width;
    }
    const patch = clipPart(part, min, max);
    if (!patch.triangles.length) continue;
    const scan = rasterize(patch, axes, target, Math.max(20_000, 4 * patch.triangles.length / 9));
    if (!scan) continue;
    const inside = cropRows(scan.layers, low.map(n=>n*ratio) as Point, high.map(n=>n*ratio) as Point);
    const fine = pack(inside, axes, part.origin, target, maxBoxes);
    if (!fine || !fine.cellCount) continue;
    const rest = pack(replaceRows(coarse, low, high), axes, part.origin, width, maxBoxes-fine.boxes.length/6);
    if (!rest) continue;
    const boxes = new Float32Array(rest.boxes.length + fine.boxes.length);
    boxes.set(rest.boxes); boxes.set(fine.boxes, rest.boxes.length);
    const detail: Detail = { min, max, width: target, cellCount: fine.cellCount, firstBox: rest.boxes.length/6 };
    return { boxes, cellCount: rest.cellCount + fine.cellCount, detail };
  }
  return null;
}

export function voxelizeSurfaces(parts: VoxelPart[], requestedWidth: number, absoluteDepth?: number) {
  if (!Number.isFinite(requestedWidth) || requestedWidth <= 0) throw new Error("显示格宽必须为正数。");
  if (absoluteDepth !== undefined && (!Number.isSafeInteger(absoluteDepth) || absoluteDepth < 0 || absoluteDepth > 52)) {
    throw new Error("显示深度超出格坐标精度。");
  }
  let remainingWork = workBudget, remainingBoxes = boxBudget;
  let actualMin = Infinity, actualMax = 0, budgetLimited = false;
  const result = parts.map((part, index) => {
    if (part.triangles.length % 9 || !part.origin.every(Number.isFinite)) throw new Error("部件格架或源三角面无效。");
    const axes = scanAxes(part);
    const remainingParts = parts.length - index;
    // Every triangle must be read even when the entire part fits into one cell.
    const maxWork = Math.max(4 * part.triangles.length / 9, Math.floor(remainingWork / remainingParts));
    const maxBoxes = Math.max(8, Math.floor(remainingBoxes / remainingParts));
    const target = absoluteDepth !== undefined && part.rootSize !== undefined
      ? part.rootSize / 2 ** absoluteDepth : requestedWidth;
    if (!Number.isFinite(target) || target <= 0) throw new Error("部件格宽必须为正数。");
    const bounds = solidBox(part, axes);
    if (bounds) {
      const packed = boxBoundary(bounds, axes, part.origin, target);
      remainingBoxes -= packed.boxes.length / 6;
      actualMin = Math.min(actualMin, target); actualMax = Math.max(actualMax, target);
      return { key: part.key, ...packed, width: target, detail: null as Detail | null };
    }
    for (let width = target; Number.isFinite(width); width *= 2) {
      const scan = rasterize(part, axes, width, maxWork);
      if (!scan) continue;
      const packed = pack(scan.layers, axes, part.origin, width, maxBoxes);
      if (!packed) continue;
      const refined = width > target ? refinePatch(part, axes, scan.layers, width, target, maxBoxes) : null;
      const chosen = refined ?? packed;
      remainingBoxes -= chosen.boxes.length / 6;
      remainingWork -= scan.work;
      actualMin = Math.min(actualMin, refined ? target : width); actualMax = Math.max(actualMax, width);
      budgetLimited ||= width > target;
      return { key: part.key, ...chosen, width, detail: refined?.detail ?? null };
    }
    throw new Error("部件超出可表示的格宽范围。");
  });
  return { parts: result, actualMin: result.length ? actualMin : requestedWidth,
    actualMax: result.length ? actualMax : requestedWidth, budgetLimited };
}
