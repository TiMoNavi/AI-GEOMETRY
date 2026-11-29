import { isMatrix, worldBounds } from "../../geometry/pose.ts";
import type { Vec3 } from "../../model/replay";
import type { VisualizationTarget } from "../../model/visualization";

/** A display guide on the candidate boxes. Material witnesses come from the solver. */
export function lowerBoundGuide(targets: VisualizationTarget[], lower: unknown): [Vec3, Vec3] | undefined {
  if (targets.length !== 2 || typeof lower !== "number" || !Number.isFinite(lower) || lower <= 0) return;
  const boxes = targets.map(({local_bounds_m: bounds, world_pose: pose}) => {
    if (!bounds || !pose) return;
    // For an oblique cell the nearest point on its AABB may lie outside the
    // actual oriented cell drawn in the scene. Keep the cell outlines alone.
    if (isMatrix(pose.axes) && !pose.axes.every(row => row.every(x => x === 0 || Math.abs(x) === 1) &&
      row.filter(x => x !== 0).length === 1)) return;
    return worldBounds(pose, bounds.min, bounds.max);
  });
  const [a, b] = boxes;
  if (!a || !b) return;
  const from: Vec3 = [0, 0, 0], to: Vec3 = [0, 0, 0];
  for (let i = 0; i < 3; i++) {
    const commonLow = Math.max(a.min[i], b.min[i]);
    const commonHigh = Math.min(a.max[i], b.max[i]);
    if (commonLow <= commonHigh) {
      from[i] = to[i] = commonLow + (commonHigh - commonLow) / 2;
    } else {
      const aFirst = a.max[i] < b.min[i];
      from[i] = aFirst ? a.max[i] : a.min[i];
      to[i] = aFirst ? b.min[i] : b.max[i];
    }
  }
  // A budget-limited candidate can inherit a lower bound from its parent.
  const distance = Math.hypot(from[0] - to[0], from[1] - to[1], from[2] - to[2]);
  const tolerance = 64 * Number.EPSILON * Math.max(lower, ...from.map(Math.abs), ...to.map(Math.abs));
  if (distance > 0 && Math.abs(distance - lower) <= tolerance) return [from, to];
}
