export type Vec3 = [number, number, number];
export type Matrix3 = [Vec3, Vec3, Vec3];
export type Rotation = Vec3 | Matrix3;
export interface Pose { translation: Vec3; axes: Rotation }
export interface Bounds { min: Vec3; max: Vec3 }
export const identityAxes: Vec3 = [1, 2, 3];

export function isMatrix(axes: Rotation): axes is Matrix3 {
  return Array.isArray(axes[0]);
}

export function matrix(axes: Rotation): Matrix3 {
  if (isMatrix(axes)) return axes;
  return axes.map(axis => [1, 2, 3].map(index => Math.abs(axis) === index ? Math.sign(axis) : 0)) as Matrix3;
}

export function dot(a: Vec3, b: Vec3): number {
  return a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
}

export function rotate(axes: Rotation, point: Vec3): Vec3 {
  if (isMatrix(axes)) return axes.map(row => dot(row, point)) as Vec3;
  return axes.map(axis => Math.sign(axis) * point[Math.abs(axis) - 1]) as Vec3;
}

export function transpose(rows: Matrix3): Matrix3 {
  return rows.map((_, i) => rows.map(row => row[i])) as Matrix3;
}

export function compose(outer: Rotation, inner: Rotation): Rotation {
  if (!isMatrix(inner) && !isMatrix(outer)) return rotate(outer, inner);
  const columns = transpose(matrix(inner));
  return matrix(outer).map(row => columns.map(col => dot(row, col))) as Matrix3;
}

export function worldPoint(pose: Pose, local: Vec3): Vec3 {
  return rotate(pose.axes, local).map((v, i) => v + pose.translation[i]) as Vec3;
}

export function worldBounds(pose: Pose, min: Vec3, max: Vec3): Bounds {
  if (!isMatrix(pose.axes)) {
    const low = rotate(pose.axes, min);
    const high = rotate(pose.axes, max);
    return { min: low.map((v, i) => Math.min(v, high[i]) + pose.translation[i]) as Vec3,
      max: high.map((v, i) => Math.max(v, low[i]) + pose.translation[i]) as Vec3 };
  }
  const rows = pose.axes;
  const face = (low: boolean) => rows.map((row, i) => {
    const corner = row.map((n, j) => (n >= 0) === low ? min[j] : max[j]) as Vec3;
    return dot(row, corner) + pose.translation[i];
  }) as Vec3;
  return { min: face(true), max: face(false) };
}

export function cubeBounds(pose: Pose | undefined, corner: Vec3, width: number): Bounds {
  const max = corner.map(v => v + width) as Vec3;
  return pose ? worldBounds(pose, corner, max) : { min: corner, max };
}
