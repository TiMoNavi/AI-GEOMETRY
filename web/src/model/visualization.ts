import type { Vec3 } from "./replay";
import type { Pose, Rotation } from "../geometry/pose";

export type VisualizationOutcome =
  | "running" | "completed" | "failed" | "clear" | "contact" | "overlap" | "unresolved" | "unavailable"
  | "recursive" | "refined";

export interface VisualizationSnapshot {
  branch: string;
  step: number;
  world_version?: number;
}

export interface VisualizationTarget {
  entity_id: string;
  part_id?: string;
  role: "subject" | "moving" | "obstacle" | "surface";
  depth?: number;
  morton?: number;
  local_bounds_m?: { min: Vec3; max: Vec3 };
  world_pose?: Pose;
}

export interface VisualizationCell {
  entity_id: string;
  part_id: string;
  depth: number;
  morton: number;
  state: "mixed" | "solid" | "boundary" | "empty" | "unknown";
  stored?: boolean;
  origin_m?: Vec3;
  size_m?: number;
  bounds_m?: { min: Vec3; max: Vec3 };
}

export interface VisualizationInterval {
  start_deg: number;
  end_deg: number;
  include_start: boolean;
  include_end: boolean;
}

export interface VisualizationMotion {
  call_id: number;
  moving: { entity_id: string; part_id: string }[];
  obstacles: { entity_id: string; part_id: string }[];
  pivot_m: Vec3;
  axis: Vec3;
  reference_angle_deg: number;
  angle_range_deg: [number, number];
  first_contact_deg: number | null;
  contact_intervals_deg: VisualizationInterval[];
  overlap_intervals_deg: VisualizationInterval[];
  unresolved_intervals_deg: VisualizationInterval[];
  complete: boolean;
  pair_coverage_complete?: boolean;
  focus_angle_deg: number;
  pairs?: VisualizationMotionPair[];
}

export interface VisualizationMotionPair {
  moving: { entity_id: string; part_id: string };
  obstacle: { entity_id: string; part_id: string };
  contact_intervals_deg: VisualizationInterval[];
  overlap_intervals_deg: VisualizationInterval[];
  unresolved_intervals_deg: VisualizationInterval[];
  complete: boolean;
}

export interface VisualizationEvidence {
  points?: Vec3[];
  segments?: [Vec3, Vec3][];
  /** Geometric guides derived from conservative bounds, never material witnesses. */
  guide_segments?: [Vec3, Vec3][];
  /** Candidate datum axes/normals are orientation cues, not measured lengths or material witnesses. */
  datum_directions?: [Vec3, Vec3][];
  datum_planes?: Vec3[][];
  polygons?: Vec3[][];
  xy_segments?: [[number, number], [number, number]][];
}

export interface TraversalTrace {
  operation: string;
  entity_id: string;
  part_id: string;
  asset_ref: string;
  tree: {origin_m: Vec3; root_size_m: number};
  translation_m?: Vec3;
  rotation_axes?: Rotation;
  event_count: number;
  visited_nodes?: number;
  selected_count?: number;
  traversal_complete: boolean;
  capture_complete: boolean;
  atoms?: {label: string; operation: string; start: number; count: number}[];
  passage?: {axis: "x" | "y" | "z"; region: {depth: number; morton: number};
    status: "through" | "blocked" | "unresolved"; stop_reason: string; witness_kind: string | null};
}

export interface TraversalEvent {
  action: string;
  depth?: number;
  morton?: number;
  state?: string;
  reason?: string;
  volume_delta_m3?: [number, number];
  volume_total_m3?: [number, number];
  previous_cell?: {depth: number; morton: number};
}

export interface VisualizationReceipt {
  schema_version: 1;
  kind: "operation" | "geometry_evidence" | "rotation_sweep" | "octree_observation" | "octree_refinement";
  snapshot: VisualizationSnapshot | null;
  outcome: VisualizationOutcome;
  result_summary?: string;
  evidence_summary?: string;
  targets: VisualizationTarget[];
  evidence?: VisualizationEvidence;
  motion?: VisualizationMotion;
  focus_angle_deg?: number;
  cells?: VisualizationCell[];
  omitted_cells?: number;
  recursion?: Record<string, unknown>;
  operation_trace?: TraversalTrace;
  traversal_event?: {call_id: number; index: number; action: string; reason?: string};
  review_call_id?: number;
  review_tool?: string;
  region_m?: [Vec3, Vec3];
}
