import { dot, worldPoint, type Pose, type Vec3 } from "../../geometry/pose.ts";
import type { VisualizationEvidence } from "../../model/visualization";

const isVector = (v: unknown): v is Vec3 => Array.isArray(v) && v.length === 3 && v.every(Number.isFinite);
const diff = (a: Vec3, b: Vec3) => a.map((x, i) => x - b[i]) as Vec3;

function fittedPose(fit: Record<string, unknown>): Pose | undefined {
  const axes = fit.rotation_axes;
  if (!isVector(fit.translation_m) || !Array.isArray(axes) || axes.length !== 3) return;
  if (isVector(axes)) {
    if (!axes.every(a => Number.isInteger(a) && a !== 0 && Math.abs(a) <= 3) || new Set(axes.map(Math.abs)).size !== 3) return;
    return {translation: fit.translation_m, axes};
  }
  if (axes.every(isVector)) return {translation: fit.translation_m, axes: [axes[0], axes[1], axes[2]]};
}

/** Outline the mathematical plane only within its recorded support box. */
function planeOutline(anchor: Vec3, normal: Vec3, min: Vec3, max: Vec3) {
  const vertices = Array.from({length: 8}, (_, corner) =>
    min.map((lo, axis) => corner & (1 << axis) ? max[axis] : lo) as Vec3);
  const distances = vertices.map(v => dot(diff(v, anchor), normal));
  const tolerance = Math.hypot(...diff(max, min)) * 1e-10;
  const points: Vec3[] = [];
  function add(point: Vec3) {
    if (points.every(p => Math.hypot(...diff(p, point)) > tolerance)) points.push(point);
  }
  vertices.forEach((a, i) => {
    if (Math.abs(distances[i]) <= tolerance) add(a);
    for (let mask = 1; mask <= 4; mask *= 2) {
      if (i & mask) continue;
      const j = i | mask;
      if (distances[i] * distances[j] >= 0) continue;
      const t = distances[i] / (distances[i] - distances[j]);
      add(a.map((x, k) => x + t * (vertices[j][k] - x)) as Vec3);
    }
  });
  if (points.length < 3) return [];
  // The projection onto the two axes least parallel to the normal preserves the convex perimeter.
  const abs = normal.map(Math.abs);
  const omitted = abs.indexOf(Math.max(...abs));
  const u = (omitted + 1) % 3, v = (omitted + 2) % 3;
  const center = (axis: number) => points.reduce((sum, p) => sum + p[axis], 0) / points.length;
  const cu = center(u), cv = center(v);
  const angle = (p: Vec3) => Math.atan2(p[v] - cv, p[u] - cu);
  return points.sort((a, b) => angle(a) - angle(b));
}

export function addFitEvidence(fit: Record<string, unknown>, evidence: VisualizationEvidence) {
  const datum = (fit.datum ?? fit.candidate_datum) as Record<string, unknown> | null;
  const pose = fittedPose(fit);
  if (!pose || fit.coordinate_space !== "asset_local" || !datum || !isVector(datum.point_m)) return;
  const anchor = datum.point_m;
  const worldAnchor = worldPoint(pose, anchor);
  (evidence.points ??= []).push(worldAnchor);
  const bounds = fit.support_bounds_m as {min?: unknown; max?: unknown} | null;
  if (!bounds || !isVector(bounds.min) || !isVector(bounds.max)) return;
  const {min, max} = bounds;
  if (min.some((x, i) => x > max[i])) return;
  const direction = datum.kind === "plane" ? datum.normal : datum.direction;
  if (!isVector(direction)) return;
  const magnitude = Math.hypot(...direction);
  const span = Math.hypot(...diff(max, min));
  if (!(magnitude > 0 && span > 0)) return;
  const unit = direction.map(n => n / magnitude) as Vec3;
  // Axis and plane signs are ambiguous, so the line extends both ways from the
  // anchor. Its length is illustrative, not an observed model edge.
  const offset = (scale: number) => worldPoint(pose, anchor.map((x, i) => x + scale * span * unit[i]) as Vec3);
  (evidence.datum_directions ??= []).push([offset(-0.25), offset(0.25)]);
  if (datum.kind === "plane") {
    const polygon = planeOutline(anchor, unit, min, max);
    if (polygon.length) (evidence.datum_planes ??= []).push(polygon.map(p => worldPoint(pose, p)));
  }
}
