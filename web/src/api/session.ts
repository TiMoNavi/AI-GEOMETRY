import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { loadStepView, type StepView } from "../model/replay";
import { documentToolsUrl, editorOwnerId, invalidProjectPath } from "./documents";
import { syncWhileOpen } from "./workspaceSync";
import type { Bounds, RegionAddress, RegionPick } from "../geometry/regionPicking";

export interface SharedRegion {
  branch: string;
  step: number;
  world_version: number;
  kind: "entity" | "node";
  entity_id: string;
  part_id: string | null;
  depth: number | null;
  morton: number | null;
  world_bounds_m: Bounds;
  local_bounds_m: Bounds;
  node: { state: string; size_m: number } | null;
  parts: { part_id: string; max_depth: number; root_size_m: number }[];
}

export interface RegionRequest {
  branch: string;
  step: number;
  address: RegionAddress | null;
  preview?: RegionPick;
}

interface SessionState {
  session_id: string;
  branch: string;
  branches: string[];
  head: number;
  tip: number;
  revision: number;
  world_version: number;
  selection: string[];
  can_undo: boolean;
  can_redo: boolean;
  undo_step?: Summary | null;
  redo_step?: Summary | null;
  region_focus?: SharedRegion | null;
}

export interface Snapshot { state: SessionState }

export interface Summary {
  step: number;
  call_id?: string;
  tool: string;
  source_message: string;
  hit_count: number;
  change_count?: number;
  selection_count?: number;
  version_before?: number;
  version_after?: number;
  status: "ok" | "failed";
  error?: string;
}

type HistoryAction = "history_undo" | "history_redo" | "history_switch";
export type ToolAction = HistoryAction | "generate_stack" | "select_top" | "translate" | "select_ids"
  | "geometry-create-assembly" | "geometry-reparent-entity" | "geometry-edit-plate-hole"
  | "geometry-rotate"
  | "geometry-edit-parametric-parts"
  | "geometry-extract-part" | "geometry-split-part" | "geometry-split-components" | "geometry-refine-region";
type ToolArgs = Record<string, unknown>;
interface ToolReply<Result> {
  status: string;
  state: SessionState;
  result: Result;
  error?: string;
  error_code?: string;
}

interface Envelope {
  tool_version?: number;
  call_id?: string;
  session_id?: string;
  branch?: string;
  expected_revision?: number;
  source_message?: string;
  traceId?: string;
  backgroundSync?: boolean;
  activityKind?: "visualization";
  activityGroupId?: string;
  canWrite?: () => boolean;
}

const browserClientId = crypto.randomUUID();

export async function callTool<Result = unknown>(tool: string, args: ToolArgs, envelope: Envelope = {}, timeoutMs = 10000) {
  const url = documentToolsUrl();
  const { traceId, backgroundSync, activityKind, activityGroupId, canWrite, ...fields } = envelope;
  const body = JSON.stringify({ tool, args, owner_id: editorOwnerId, ...fields,
    ...(activityKind && { activity_kind: activityKind }),
    ...(activityGroupId && { activity_group_id: activityGroupId }) });
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    "X-AnGrid-Client": "browser",
    "X-AnGrid-Client-Id": browserClientId,
  };
  if (traceId) headers["X-AnGrid-Trace-Id"] = traceId;
  if (backgroundSync) headers["X-AnGrid-Background"] = "sync";
  let canRetry = envelope.call_id !== undefined;
  for (;;) {
    if (canWrite && !canWrite()) throw new Error("当前页面为只读浏览。");
    let response: Response | undefined;
    let content: string;
    try {
      response = await fetch(url, {
        method: "POST",
        signal: AbortSignal.timeout(timeoutMs),
        headers,
        body,
      });
      content = await response.text();
    } catch (error) {
      if (!canRetry || (response && !response.ok)) throw error;
      canRetry = false;
      continue;
    }
    if (!response.headers.get("Content-Type")?.includes("application/json")) {
      throw new Error("请检查本地工作台服务是否正在运行。");
    }
    const reply: ToolReply<Result> = JSON.parse(content);
    if (!response.ok || reply.status !== "ok") {
      if (reply.error_code === "session_conflict") {
        throw new Error("工作会话已更换，请核对新会话后重试。");
      }
      if (reply.error_code === "revision_conflict" || reply.error_code === "branch_conflict") {
        throw new Error("会话已更新，请核对当前执行位置后重试。");
      }
      throw new Error(reply.error || `请求失败（${response.status}）`);
    }
    return reply;
  }
}

export interface CapturedViews {
  branch: string;
  step: number;
  world_version: number;
  images: { view: string; mime_type: string; width: number; height: number; data: string }[];
}

export async function captureViews(sessionId: string, branch: string, step: number,
  options: { entity_id?: string; part_id?: string; layout?: "sheet" } = {}) {
  const { result } = await callTool<CapturedViews>("capture_view", { branch, step, ...options }, {
    session_id: sessionId, branch, tool_version: 1,
  }, 60000);
  return result;
}

export interface CubeClearanceResult {
  branch: string;
  step: number;
  world_version: number;
  entity_id: string;
  metric: string;
  interval_m: [number, number];
  verdict: "inside" | "surface" | "outside";
  visited_nodes: number;
  met_tolerance: boolean;
  stop_reason: string;
  evidence: { point_m: number[]; bounds_m: number[][]; source: string };
}

export interface SceneDistanceResult {
  branch: string;
  step: number;
  world_version: number;
  metric: string;
  source_policy: "exact_v1_cube" | "voxel_only";
  source_volume_classification: "exact_v1_cube" | "solid_for_closed_meshes" | "unknown_if_open_mesh" | "unknown_volume";
  interval_m: [number, number] | null;
  interval_width_m: number | null;
  verdict: "inside_or_surface" | "outside" | "undetermined" | "empty";
  visited_nodes: number;
  met_tolerance: boolean;
  stop_reason: string;
  query_options: { epsilon_m: number; max_cells: number; source_policy: string };
  evidence: {
    point_m: number[];
    witness_entity_id: string | null;
    witness_point_m: number[] | null;
    source: string;
    preprocessing_entities: number;
    preprocessing_nodes: number;
  };
}

export async function queryCubeClearance(
  sessionId: string,
  branch: string,
  step: number,
  entityId: string,
  pointMeters: number[],
  epsilonMeters: number,
  maxCells: number,
) {
  const { result } = await callTool<CubeClearanceResult>("query_cube_clearance", {
    branch, step, entity_id: entityId, point_m: pointMeters,
    query_options: { epsilon_m: epsilonMeters, max_cells: maxCells, source_policy: "exact_v1_cube" },
  }, { session_id: sessionId, branch, tool_version: 1 });
  return result;
}

export async function querySceneDistance(
  sessionId: string,
  branch: string,
  step: number,
  pointMeters: number[],
  epsilonMeters: number,
  maxCells: number,
  sourcePolicy?: "exact_v1_cube" | "voxel_only",
) {
  const queryOptions: Record<string, unknown> = { epsilon_m: epsilonMeters, max_cells: maxCells };
  if (sourcePolicy) queryOptions.source_policy = sourcePolicy;
  const { result } = await callTool<SceneDistanceResult>("query_scene_distance", {
    branch, step, point_m: pointMeters,
    query_options: queryOptions,
  }, { session_id: sessionId, branch, tool_version: 1 });
  return result;
}

function message(error: unknown) {
  return error instanceof Error ? error.message : String(error);
}

export const pageSize = 20;
interface HistoryPage {
  branch: string;
  start: number;
  end: number;
  steps: Summary[];
}

export function useHistoryView(sessionId: string, branch: string, step: number, tip: number, pageStart: number) {
  const pageEnd = Math.min(pageStart + pageSize - 1, tip);
  const cache = useRef<{ view: StepView; page: HistoryPage } | null>(null);
  const [loaded, setLoaded] = useState(cache.current);
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    let timer: number;
    const envelope = { session_id: sessionId, branch, backgroundSync: true };
    async function read() {
      const previous = cache.current;
      try {
        const [view, page] = await Promise.all([
          previous?.view.branch === branch && previous.view.step === step ? previous.view
            : callTool("state_read", { step }, envelope).then(reply => loadStepView(reply.result)),
          previous?.page.branch === branch && previous.page.start === pageStart && previous.page.end === pageEnd
            ? previous.page : callTool<{ branch: string; steps: Summary[] }>("history_read",
              { before_step: pageEnd + 1, limit: Math.max(0, pageEnd - pageStart + 1) }, envelope)
              .then(({ result }) => ({ branch: result.branch, start: pageStart, end: pageEnd, steps: result.steps })),
        ]);
        if (!active) return;
        if (view.branch !== branch || view.step !== step || page.branch !== branch ||
            page.steps.length !== Math.max(0, pageEnd - pageStart + 1) ||
            page.steps.some((s, i) => s.step !== pageStart + i)) {
          throw new Error("读取的步骤或历史页与请求不一致。");
        }
        cache.current = { view, page };
        setLoaded(cache.current);
        setError("");
      } catch (err) {
        if (!active) return;
        setError(message(err));
        timer = window.setTimeout(read, 1200);
      }
    }
    void read();
    return () => { active = false; window.clearTimeout(timer); };
  }, [sessionId, branch, step, pageStart, pageEnd]);
  return { view: loaded?.view, steps: loaded?.page.steps ?? [], error,
    ready: loaded?.view.branch === branch && loaded.view.step === step && loaded.page.start === pageStart &&
      loaded.page.end === pageEnd && !error };
}

export function useSession(writable: boolean) {
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [connectionError, setConnectionError] = useState("");
  const [actionError, setActionError] = useState("");
  const [busy, setBusy] = useState(false);
  const [regionDraft, setRegionDraft] = useState<RegionRequest | null>(null);
  const queuedFocus = useRef<RegionRequest | null>(null);
  const focusing = useRef(false);
  const writing = useRef(false);
  const lastState = useRef<SessionState | null>(null);
  const request = useRef(0);
  // A retry or the second half of an import can outlive this render's lease.
  const writeAccess = useRef(writable);
  useLayoutEffect(() => {
    writeAccess.current = writable;
    return () => { writeAccess.current = false; };
  }, [writable]);
  const canWrite = () => writeAccess.current;

  const refresh = useCallback(async () => {
    const id = ++request.current;
    try {
      const { state } = await callTool("history_read", { limit: 0 }, { backgroundSync: true });
      if (id !== request.current) return;
      if (typeof state.session_id !== "string" || !state.session_id) {
        throw new Error("本地服务未返回工作会话 ID。");
      }
      if (!Number.isInteger(state.head) || state.head < 0 || state.head > state.tip) {
        throw new Error("分支的执行位置与记录不一致。");
      }
      if (lastState.current?.session_id !== state.session_id || lastState.current.revision !== state.revision) {
        lastState.current = state;
        setSnapshot({ state });
      }
      setConnectionError("");
    } catch (error) {
      if (id === request.current) {
        lastState.current = null;
        setConnectionError(message(error));
      }
    }
  }, []);

  useEffect(() => {
    if (invalidProjectPath) return;
    const stop = syncWhileOpen(async () => {
      if (!writing.current) await refresh();
    }, 1200);
    return () => { stop(); ++request.current; };
  }, [refresh]);

  async function writeTool(tool: string, args: ToolArgs, sourceMessage?: string, traceId?: string, version = 1) {
    if (writing.current || !snapshot) throw new Error("正在提交另一项操作。");
    writing.current = true;
    ++request.current;
    setBusy(true);
    setActionError("");
    try {
      const { branch, session_id, revision } = snapshot.state;
      return await callTool(tool, args, { tool_version: version, call_id: crypto.randomUUID(), branch, session_id,
        expected_revision: revision, source_message: sourceMessage, traceId, canWrite }, 300000);
    } finally {
      // Also fetch the actual state after a conflict or an interrupted response.
      await refresh();
      writing.current = false;
      setBusy(false);
    }
  }

  async function act(tool: ToolAction, args: ToolArgs = {}, sourceMessage?: string, traceId?: string) {
    if (writing.current || !snapshot) return;
    try { await writeTool(tool, args, sourceMessage, traceId); }
    catch (error) { setActionError(message(error)); }
  }

  async function focusRegion(requested: RegionRequest) {
    if (!snapshot || (writing.current && !focusing.current)) return;
    queuedFocus.current = requested;
    setRegionDraft(requested);
    if (focusing.current) return;
    focusing.current = true;
    writing.current = true;
    ++request.current;
    setBusy(true);
    setActionError("");
    try {
      let current = snapshot.state;
      // A quick second/third click advances immediately in the view. Send the latest
      // addressed target after the previous write returns its new revision.
      while (queuedFocus.current) {
        const next = queuedFocus.current;
        queuedFocus.current = null;
        const args = { branch: next.branch, step: next.step, ...(next.address ?? { clear: true }) };
        const reply = await callTool("set_region_focus", args, { tool_version: 1, branch: current.branch,
          session_id: current.session_id, expected_revision: current.revision, call_id: crypto.randomUUID(), canWrite });
        current = reply.state;
        lastState.current = current;
        setSnapshot({ state: current });
      }
    } catch (error) {
      queuedFocus.current = null;
      focusing.current = false;
      setActionError(message(error));
      await refresh();
    } finally {
      focusing.current = false;
      writing.current = false;
      setRegionDraft(null);
      setBusy(false);
    }
  }

  async function addModel(tool: string, args: ToolArgs, entityId: string, description: string) {
    if (writing.current || !snapshot) return;
    writing.current = true;
    ++request.current;
    setBusy(true);
    setActionError("");
    let assetImported = false;
    const traceId = crypto.randomUUID();
    try {
      const current = snapshot.state;
      const imported = await callTool<{
        asset_ref: string;
      }>(tool, args, { tool_version: 1, call_id: crypto.randomUUID(), branch: current.branch,
        session_id: current.session_id, expected_revision: current.revision,
        source_message: description, traceId, canWrite }, 300000);
      assetImported = true;
      await callTool("instantiate_geometry_asset", {
        base_version: imported.state.world_version,
        asset_ref: imported.result.asset_ref,
        entity_id: entityId,
        translation_m: [0, 0, 0],
      }, { tool_version: 1, call_id: crypto.randomUUID(), branch: current.branch,
        session_id: current.session_id, expected_revision: imported.state.revision,
        source_message: `将 ${entityId} 加入场景`, traceId, canWrite }, 300000);
    } catch (error) {
      setActionError(assetImported
        ? `模型资产已保存，加入场景失败：${message(error)}`
        : message(error));
    } finally {
      await refresh();
      writing.current = false;
      setBusy(false);
    }
  }
  function importModel(sourcePath: string, voxelSize: number, partIds: string[], entityId: string) {
    return addModel("import_model", { source_path: sourcePath, voxel_size_m: voxelSize,
      ...(partIds.length ? { part_ids: partIds } : {}) }, entityId, `导入 GLB ${sourcePath}`);
  }
  return { snapshot, connectionError, actionError, busy, act, writeTool, addModel, importModel, regionDraft, focusRegion };
}
