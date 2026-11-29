import type { TranslationPath, VisualizationEvidence, VisualizationTarget } from "../../model/visualization";
import type { Vec3 } from "../../model/replay";

const vector = (v: unknown): v is Vec3 => Array.isArray(v) && v.length === 3 && v.every(Number.isFinite);
const parameter = (t: unknown): t is number => typeof t === "number" && t >= 0 && t <= 1;
const fields = (v: unknown): Record<string, unknown> => v && typeof v === "object" ? v as Record<string, unknown> : {};

function member(entity: unknown, part: unknown, role: "moving" | "obstacle"): VisualizationTarget | undefined {
  if (typeof entity !== "string" || !entity || entity.endsWith("…") ||
      (part != null && (typeof part !== "string" || !part || part.endsWith("…")))) return;
  return {entity_id: entity, ...(typeof part === "string" && {part_id: part}), role};
}

/** A recorded world-space parametric path is sufficient to replay the checked poses. */
export function translationPath(r: Record<string, unknown>): TranslationPath | undefined {
  const domain = r.parameter_interval;
  if (r.coordinate_space !== "world" || !Array.isArray(domain) || domain.length !== 2 ||
      domain[0] !== 0 || domain[1] !== 1 || !vector(r.start_offset_m) || !vector(r.displacement_m)) return;
  if (r.omitted_fields && (!("moving_part_id" in r) || !("fixed_part_id" in r))) return;
  const moving = member(r.moving_entity_id, r.moving_part_id, "moving");
  const fixed = member(r.fixed_entity_id, r.fixed_part_id, "obstacle");
  if (!moving || !fixed) return;
  const witnesses: TranslationPath["witnesses"] = [];
  const first = r.first_boundary_contact_t;
  if (parameter(first)) witnesses.push({t: first, label: r.complete === true ? "首次边界接触" : "已记录边界接触"});
  const penetration = fields(r.penetration_witness);
  const points = penetration.points_m;
  if (parameter(penetration.contact_t)) {
    const evidence = Array.isArray(points) && points.length && points.every(vector) ? {points} : undefined;
    witnesses.push({t: penetration.contact_t, label: "穿入见证", evidence});
  }
  const end = [r.support_witness, r.end_area_witness].map(w => fields(w).polygon_m)
    .find((p): p is Vec3[] => Array.isArray(p) && p.length >= 3 && p.every(vector));
  if (end) witnesses.push({t: 1, label: r.end_support_contact === true ? "终点支承接触" : "终点面接触", evidence: {polygons: [end]}});
  return {moving, fixed, start_offset_m: r.start_offset_m, displacement_m: r.displacement_m,
    complete: r.complete === true, ...(typeof r.penetration === "boolean" && {penetration: r.penetration}),
    ...(typeof r.end_support_contact === "boolean" && {end_support_contact: r.end_support_contact}),
    ...(parameter(first) && {first_contact_t: first}), witnesses};
}

export function pathOffset(path: TranslationPath, t: number): Vec3 {
  return path.start_offset_m.map((value, i) => value + t * path.displacement_m[i]) as Vec3;
}

export function pathEvidence(path: TranslationPath, t: number): VisualizationEvidence | undefined {
  const witnesses = path.witnesses.filter(w => w.t === t && w.evidence);
  if (!witnesses.length) return;
  return {points: witnesses.flatMap(w => w.evidence?.points ?? []), polygons: witnesses.flatMap(w => w.evidence?.polygons ?? [])};
}
