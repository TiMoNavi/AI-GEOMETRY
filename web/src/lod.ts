export function maxProxyLevel(cellPixels: number, thresholdPixels: number) {
  if (!Number.isFinite(cellPixels) || !Number.isFinite(thresholdPixels) ||
      cellPixels <= 0 || thresholdPixels <= 0) return 0;
  return Math.max(0, Math.min(6, Math.floor(Math.log2(thresholdPixels / cellPixels))));
}

export function surfaceDisplayLevel(roots: {min: number; max: number}, choice: number | null, params: URLSearchParams) {
  const numeric = params.get("detail");
  const metres = Number(params.get("cell_m"));
  const base = 6;
  const forWidth = (width: number) => Math.ceil(Math.log2(roots.max / width)) - base;
  const requested = choice ?? (numeric !== null && /^\d+$/.test(numeric) ? Number(numeric)
    : metres > 0 && Number.isFinite(metres) ? forWidth(metres) : 0);
  const level = Math.min(6, Math.max(0, requested));
  const depth = base + level;
  return {level, depth, min: roots.min / 2 ** depth, max: roots.max / 2 ** depth};
}
