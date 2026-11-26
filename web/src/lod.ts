export function maxProxyLevel(cellPixels: number, thresholdPixels: number) {
  if (!Number.isFinite(cellPixels) || !Number.isFinite(thresholdPixels) ||
      cellPixels <= 0 || thresholdPixels <= 0) return 0;
  return Math.max(0, Math.min(6, Math.floor(Math.log2(thresholdPixels / cellPixels))));
}
