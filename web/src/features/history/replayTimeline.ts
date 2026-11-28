import { decodeMorton, type Vec3 } from "../../model/replay.ts";
import { lowerBoundGuide } from "./clearanceReview.ts";
import type { VisualizationReceipt, VisualizationTarget } from "../../model/visualization";

export interface ReplayPosition {
  branch: string;
  step: number;
}

export interface ReplayAgentEvent {
  id?: number;
  role: "user" | "assistant" | "system";
  event_type: string;
  content: string;
  trace_id?: string | null;
  created_at: number;
}

export interface ReplayCallRecord {
  id: number;
  trace_id?: string | null;
  tool: string;
  title?: string;
  source_message: string | null;
  args?: unknown;
  result?: unknown;
  status: "ok" | "failed" | "running";
  error?: string | null;
  started_at: string;
  finished_at?: string | null;
  before?: {branch: string; head: number};
  visualization?: VisualizationReceipt;
  stages?: { name: string; at?: string; handler?: string }[];
}

export function operationEventVisualization(receipt: VisualizationReceipt, callId: number,
  event: Record<string, unknown>, index: number): VisualizationReceipt {
  const targets: VisualizationTarget[] = (Array.isArray(event.targets) ? event.targets : []).flatMap(value => {
    const target = object(value);
    const depth = target.depth, morton = target.morton;
    const tree = object(target.tree);
    const origin = tree.origin_m;
    const rootSize = tree.root_size_m;
    if (typeof target.entity_id !== "string" || typeof depth !== "number" || !Number.isSafeInteger(depth) ||
        typeof morton !== "number" || !Number.isSafeInteger(morton) || depth < 0 || depth > 17 ||
        morton < 0 || morton >= 8 ** depth || !point(origin) ||
        typeof rootSize !== "number" || !Number.isFinite(rootSize) || rootSize <= 0) return [];
    const width = rootSize / 2 ** depth;
    const address = decodeMorton(morton, depth);
    const min = origin.map((value, axis) => value + address[axis] * width) as Vec3;
    const {translation, axes} = object(target.world_pose);
    const validAxes = (point(axes) && new Set(axes.map(Math.abs)).size === 3 &&
      axes.every(v => [1, 2, 3].includes(Math.abs(v)))) ||
      (Array.isArray(axes) && axes.length === 3 && axes.every(point));
    return [{entity_id: target.entity_id, ...(typeof target.part_id === "string" && {part_id: target.part_id}),
      role: target.role === "moving" || target.role === "obstacle" ? target.role : "subject",
      depth, morton, local_bounds_m: {min,
        max: min.map(value => value + width) as Vec3},
      ...(point(translation) && validAxes && {world_pose: {translation, axes} as VisualizationTarget["world_pose"]})}];
  });
  const recorded = object(event.evidence);
  const points = Array.isArray(recorded.points) ? recorded.points.filter(point) : [];
  const segments = Array.isArray(recorded.segments) ? recorded.segments.filter(
    (pair): pair is [Vec3, Vec3] => Array.isArray(pair) && pair.length === 2 && pair.every(point)) : [];
  const distanceKnown = event.distance_unit === "m";
  const guide = distanceKnown ? lowerBoundGuide(targets, event.lower_bound_m) : undefined;
  const measurements = [
    distanceKnown && typeof event.lower_bound_m === "number" &&
      `当前格对外包距离下界 ${Number(event.lower_bound_m.toPrecision(5))} m`,
    distanceKnown && typeof event.upper_witness_m === "number" &&
      `当前材料点见证上界 ${Number(event.upper_witness_m.toPrecision(5))} m`,
    typeof event.pair_tests === "number" && `累计已检查 ${event.pair_tests.toLocaleString("zh-CN")} 对`,
    typeof event.pending_pairs === "number" && `待处理 ${event.pending_pairs.toLocaleString("zh-CN")} 对`,
  ].filter((value): value is string => !!value);
  const action = typeof event.action === "string" ? event.action : "visit";
  const reason = typeof event.reason === "string" ? event.reason : undefined;
  return {schema_version: receipt.schema_version, kind: receipt.kind, snapshot: receipt.snapshot,
    outcome: "running", targets, evidence: points.length || segments.length || guide ?
      {points, segments, guide_segments: guide ? [guide] : []} : undefined,
    result_summary: measurements.join(" · ") || undefined,
    evidence_summary: [action, reason].filter(Boolean).join(" · "),
    traversal_event: {call_id: callId, index, action, reason}};
}

function point(value: unknown): value is Vec3 {
  return Array.isArray(value) && value.length === 3 && value.every(n => typeof n === "number" && Number.isFinite(n));
}

export interface ReplayOperation<T> {
  id: string;
  timestamp: number;
  traceId?: string | null;
  position: ReplayPosition;
  before?: ReplayPosition;
  value: T;
}

export interface ReplayAgentItem {
  kind: "agent";
  id: string;
  timestamp: number;
  traceId: string;
  position: ReplayPosition;
  event: ReplayAgentEvent;
}

export interface ReplayOperationItem<T> {
  kind: "operation";
  id: string;
  timestamp: number;
  traceId?: string | null;
  position: ReplayPosition;
  value: T;
}

export type ReplayTimelineItem<T> = ReplayAgentItem | ReplayOperationItem<T>;

export interface ParsedReplayOperation {
  intent: string;
  parameters: string[];
  conclusion: string;
  evidence: string;
  status: "ok" | "failed" | "running";
}

function object(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown> : {};
}

function parameterValue(value: unknown): string {
  if (value === null) return "空";
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  if (Array.isArray(value)) {
    if (value.every(item => typeof item === "number" || typeof item === "string"))
      return value.join(", ");
    if (value.length > 0 && value.every(item => item && typeof item === "object" && "entity_id" in item)) {
      return value.map(item => {
        const member = object(item);
        return [member.entity_id, member.part_id].filter(Boolean).join(" / ");
      }).join(" · ");
    }
    return `${value.length} 项`;
  }
  const record = object(value);
  const identity = [record.entity_id, record.part_id].filter(item => typeof item === "string");
  if (identity.length) return identity.join(" / ");
  const address = [record.depth != null && `D${record.depth}`, record.morton != null && `Morton ${record.morton}`]
    .filter(Boolean);
  if (address.length) return address.join(" · ");
  return Object.keys(record).length ? `${Object.keys(record).length} 个字段` : "对象";
}

function fieldName(value: string): string {
  return value.replace(/_m3?$/u, match => match === "_m3" ? "（m³）" : "（m）")
    .replace(/_deg$/u, "（°）").replace(/_/gu, " ");
}

export function parseReplayOperation(call: ReplayCallRecord, title: string): ParsedReplayOperation {
  const args = object(call.args);
  const result = object(call.result);
  const receipt = call.visualization;
  const parameters = Object.entries(args)
    .filter(([key]) => !["branch", "step", "call_id", "trace_id"].includes(key))
    .map(([key, value]) => `${fieldName(key)} ${parameterValue(value)}`);
  const rawConclusion = result.summary ?? result.result_summary ?? result.status;
  const conclusion = call.error ?? receipt?.result_summary ??
    (typeof rawConclusion === "string" ? rawConclusion : "");
  return {
    intent: call.source_message?.trim() || title,
    parameters,
    conclusion,
    evidence: receipt?.evidence_summary ?? "",
    status: call.status,
  };
}

function timestampRank(item: ReplayTimelineItem<unknown>): number {
  if (item.kind === "operation") return 2;
  if (item.event.role === "user") return 0;
  return item.event.event_type === "progress" ? 1 : 3;
}

export function mergeReplayTimeline<T>(
  operations: ReplayOperation<T>[],
  events: ReplayAgentEvent[],
  initialPosition: ReplayPosition,
  traceScope?: string,
): ReplayTimelineItem<T>[] {
  const byTrace = new Map<string, ReplayOperation<T>[]>();
  for (const operation of [...operations].sort((a, b) => a.timestamp - b.timestamp)) {
    if (!operation.traceId) continue;
    const peers = byTrace.get(operation.traceId);
    if (peers) peers.push(operation);
    else byTrace.set(operation.traceId, [operation]);
  }
  const operationItems: ReplayOperationItem<T>[] = operations.map(operation => ({
    kind: "operation", id: operation.id, timestamp: operation.timestamp,
    traceId: operation.traceId, position: operation.position, value: operation.value,
  }));
  const agentItems: ReplayAgentItem[] = events.flatMap((event, index) => {
    const traceId = event.trace_id;
    if (!traceId || !(traceId === traceScope || byTrace.has(traceId)) || !["message", "progress"].includes(event.event_type) ||
        event.role === "system") return [];
    const peers = byTrace.get(traceId) ?? [];
    const timestamp = event.created_at * 1000;
    const runningOperation = [...peers].reverse().find(operation => {
      const value = object(operation.value);
      const call = object(value.call ?? value);
      const finished = typeof call.finished_at === "string" ? Date.parse(call.finished_at) : Number.NaN;
      return operation.timestamp <= timestamp &&
        (call.status === "running" || (Number.isFinite(finished) && timestamp <= finished));
    });
    const next = peers.find(operation => operation.timestamp > timestamp);
    const previous = [...peers].reverse().find(operation => operation.timestamp <= timestamp);
    const position = runningOperation?.before ?? previous?.position ?? next?.before ?? next?.position ?? initialPosition;
    return [{kind: "agent", id: event.id != null ? `note-${event.id}` : `agent-${traceId}-${event.created_at}-${index}`,
      timestamp, traceId, position, event}];
  });
  agentItems.sort((left, right) => left.timestamp - right.timestamp ||
    (left.event.id ?? 0) - (right.event.id ?? 0));
  return [...operationItems, ...agentItems].sort((left, right) =>
    left.timestamp - right.timestamp || timestampRank(left as ReplayTimelineItem<unknown>) -
      timestampRank(right as ReplayTimelineItem<unknown>));
}
