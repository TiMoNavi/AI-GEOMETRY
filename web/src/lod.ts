import type { Vec3 } from "./replay";

export function maxProxyLevel(cellPixels: number, thresholdPixels: number) {
  if (!Number.isFinite(cellPixels) || !Number.isFinite(thresholdPixels) ||
      cellPixels <= 0 || thresholdPixels <= 0) return 0;
  return Math.max(0, Math.min(6, Math.floor(Math.log2(thresholdPixels / cellPixels))));
}


export function proxyEntityId(
  ids: string[], positions: Map<string, Vec3>, point: Vec3, normal: Vec3, cellSize: number,
): string | null {
  if (!ids.length) return null;
  let best = ids[0];
  let bestSurface = -Infinity;
  let bestDistance = Infinity;
  for (const id of ids) {
    const corner = positions.get(id);
    if (!corner) continue;
    const center = corner.map(value => value + cellSize / 2) as Vec3;
    const surface = center.reduce((sum, value, axis) => sum + value * normal[axis], 0);
    const distance = center.reduce((sum, value, axis) => sum + (value - point[axis]) ** 2, 0);
    if (surface > bestSurface + 1e-8 || (Math.abs(surface - bestSurface) <= 1e-8 &&
        (distance < bestDistance - 1e-8 || (Math.abs(distance - bestDistance) <= 1e-8 && id < best)))) {
      best = id;
      bestSurface = surface;
      bestDistance = distance;
    }
  }
  return best;
}
