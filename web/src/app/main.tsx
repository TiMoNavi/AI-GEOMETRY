import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { ArrowUpFromLine, Axis3d, Box, Boxes, Check, ChevronLeft, ChevronRight,
  Bot, Code2, Cuboid, GitBranch, History, Layers3, ListVideo, MessageSquare,
  Pause, Play, Redo2, RotateCcw, Scan, Undo2, UserRound, X } from "lucide-react";
import RegionViewport from "../features/viewport/RegionFocus";
import SurfaceViewport, { readRotationCall, useLatestRotation, type RotationCall } from "../features/viewport/SurfaceViewport";
import CatalogConsole, { type WriteTool } from "../features/tools/CatalogConsole";
import DocumentFiles from "../features/documents/DocumentFiles";
import { documentAgentUrl, documentId, invalidProjectPath, isLibraryPage } from "../api/documents";
import { useEditorLease, type EditorLeaseStatus } from "../features/documents/editorLease";
import ViewCapture from "../features/viewport/ViewCapture";
import QueryPrecision from "../features/geometry/QueryPrecision";
import GeometryTools from "../features/geometry/GeometryTools";
import ExecutionLog, { type ExecutionPosition } from "../features/history/ExecutionLog";
import AgentChat from "../features/agent/AgentChat";
import QuestionCoverage from "../features/agent/QuestionCoverage";
import RecentCallHistory, { isEdit, stepHistory, useJournal } from "../features/history/RecentCallHistory";
import HistoryPlayback, { type HistoryItem, type HistoryRun } from "../features/history/HistoryPlayback";
import { callTargetLabel, type ReportedPartLabels } from "../features/history/spatialReview";
import ProjectFindings, { surfaceRegions, type Finding } from "../features/history/ProjectFindings";
import { previewStep, type Frame } from "../model/replay";
import type { VisualizationReceipt } from "../model/visualization";
import { mergeReplayTimeline, type ReplayAgentEvent, type ReplayOperation } from "../features/history/replayTimeline";
import { callTool, pageSize, useHistoryView, useSession, type RegionRequest, type Summary, type ToolAction, type Snapshot } from "../api/session";
import { ToolCatalogProvider, toolTitle, useToolCatalog } from "../features/tools/toolCatalog";
import "./style.css";

const durationMs = 2000;
interface AgentReplayState {events: ReplayAgentEvent[]; running: boolean}
async function readReplayNotes(traceIds: string[], signal?: AbortSignal): Promise<AgentReplayState> {
  const events: ReplayAgentEvent[] = [];
  const turns = new Map<string, string>();
  for (let start = 0; start < traceIds.length; start += 100) {
    let cursor: number | undefined;
    do {
      const params = new URLSearchParams({limit: "500"});
      for (const id of traceIds.slice(start, start + 100)) params.append("trace_id", id);
      if (cursor !== undefined) params.set("after", String(cursor));
      const timeout = AbortSignal.timeout(15000);
      const requestSignal = signal ? AbortSignal.any([signal, timeout]) : timeout;
      const response = await fetch(documentAgentUrl("replay") + "?" + params,
        {cache: "no-store", signal: requestSignal});
      if (!response.ok) throw new Error(`读取 AI 阶段说明失败（HTTP ${response.status}）`);
      const page = await response.json() as {events: ReplayAgentEvent[]; next_after: number | null;
        turns: {trace_id: string; status: string}[]};
      events.push(...page.events);
      for (const turn of page.turns) turns.set(turn.trace_id, turn.status);
      cursor = page.next_after ?? undefined;
    } while (cursor !== undefined);
  }
  return {events, running: [...turns.values()].some(status => status === "running")};
}

const descriptions = {
  generate_stack: { title: "生成方块堆", icon: Boxes },
  instantiate_geometry_asset: { title: "实例化几何资产", icon: Box },
  "geometry-edit-plate-hole": { title: "编辑平板通孔", icon: Cuboid },
  "geometry-edit-parametric-parts": { title: "联动部件尺寸与轮廓", icon: Cuboid },
  "geometry-create-assembly": { title: "创建装配", icon: Boxes },
  "geometry-reparent-entity": { title: "更改父部件", icon: GitBranch },
  "geometry-extract-part": { title: "提取为独立实体", icon: Boxes },
  "geometry-split-part": { title: "用平面拆分部件", icon: Cuboid },
  "geometry-split-components": { title: "按连通性拆件", icon: Boxes },
  "geometry-refine-region": { title: "细化边界格", icon: Layers3 },
  "geometry-offset-planar-patch": { title: "偏移连通平面选区", icon: ArrowUpFromLine },
  select_top: { title: "选中顶层", icon: Scan },
  select_ids: { title: "按 ID 选中", icon: Scan },
  translate: { title: "移动方块", icon: ArrowUpFromLine },
  "geometry-rotate": { title: "绕枢轴旋转", icon: RotateCcw },
};
function describe(s: { tool: string }) {
  return descriptions[s.tool as keyof typeof descriptions] ?? { title: s.tool, icon: Code2 };
}
function detail(s: Summary) {
  if (s.status === "failed") {
    const error = (s.error ?? "操作失败").trim().replace(/\s+/g, " ");
    return `未完成：${error.length > 76 ? `${error.slice(0, 75)}…` : error}`;
  }
  const changeCount = s.change_count ?? 0;
  const selectionCount = s.selection_count ?? 0;
  const affected = s.change_count === undefined
    ? "受影响对象数未记录"
    : changeCount > 0 ? `修改 ${changeCount} 个对象` : `几何未变，选中 ${selectionCount} 个对象`;
  const version = typeof s.version_before === "number" && typeof s.version_after === "number"
      && s.version_before !== s.version_after
    ? ` · 世界版本 v${s.version_before} → v${s.version_after}` : "";
  return `命中 ${s.hit_count} 个对象 · ${affected}${version}`;
}
function editIntent(s: Summary, fallback: string) {
  const message = (s.source_message ?? "").trim().replace(/\s+/g, " ");
  if (s.tool === "instantiate_geometry_asset") {
    const subject = /房间|room/i.test(message) ? "房间"
      : /door|门扇|门与把手|门及把手/i.test(message) ? "门与把手"
      : /chair|椅/i.test(message) ? /状态二/.test(message) ? "状态二椅子" : /原位/.test(message) ? "原位椅子" : "椅子"
      : "几何资产";
    return {category: "场景搭建", title: `放置${subject}`};
  }
  if (s.tool === "geometry-extract-part") {
    const chair = /chair|椅/i.test(message);
    return {category: /状态一/.test(message) ? "保存状态 1" : "建立可移动对象",
      title: chair ? "将椅子从房间中独立出来" : "将部件独立为实体"};
  }
  if (s.tool === "translate") {
    return {category: /状态二/.test(message) ? "设置状态 2 椅位" : "调整对象位置",
      title: /椅子|chair/i.test(message) ? "移动椅子到目标位置" : "移动对象到目标位置"};
  }
  if (s.tool === "geometry-rotate") return {category: "姿态变化",
    title: /door|门扇|门/i.test(message) ? "调整门扇姿态" : "调整对象姿态"};
  const sentence = message.split(/[，,。.!！?？]/u)[0]?.trim();
  return {category: "世界状态变化", title: sentence || fallback};
}
type Playback = "stopped" | "single";
type Drawer = "history" | "calls" | "ai" | null;
type LeftPanel = "history" | "world" | "tools";

interface WorkbenchProps {
  snapshot: Snapshot;
  lease: EditorLeaseStatus;
  busy: boolean;
  writeTool: WriteTool;
  act: (tool: ToolAction, args?: Record<string, unknown>, sourceMessage?: string) => Promise<void>;
  importModel: (sourcePath: string, voxelSize: number, partIds: string[], entityId: string) => Promise<void>;
  addModel: (tool: string, args: Record<string, unknown>, entityId: string, description: string) => Promise<void>;
  focusRegion: (request: RegionRequest) => Promise<void>;
  regionDraft: RegionRequest | null;
  error: string;
}

function GeometryControls({ frame, busy, act, importModel }: Pick<WorkbenchProps, "busy" | "act" | "importModel"> & { frame: Frame }) {
  const [offsets, setOffsets] = useState(["0", "0", "0"]);
  const [sourcePath, setSourcePath] = useState("competition/AI-Geometry-Models/GLTF/AI_Geometry_Input.glb");
  const [parts, setParts] = useState("A002");
  const [voxelSize, setVoxelSize] = useState("0.1");
  const [entityId, setEntityId] = useState("imported-model");
  const delta = offsets.map(Number);
  const validMove = offsets.every(value => value.trim() !== "") && delta.every(Number.isFinite)
    && delta.some(value => value !== 0) && frame.selection.length > 0;
  const validImport = sourcePath.trim() !== "" && entityId.trim() !== ""
    && Number.isFinite(Number(voxelSize)) && Number(voxelSize) > 0;
  return <section className="geometry-controls" aria-label="几何编辑">
    <h3><Box size={15}/>几何编辑</h3>
    <form className="model-import" onSubmit={event => {
      event.preventDefault();
      if (busy || !validImport) return;
      void importModel(sourcePath.trim(), Number(voxelSize),
        parts.split(",").map(part => part.trim()).filter(Boolean), entityId.trim());
    }}>
      <strong>导入 GLB 模型</strong>
      <label>项目内 GLB 路径<input aria-label="GLB 模型路径" value={sourcePath}
        onChange={event => setSourcePath(event.target.value)}/></label>
      <label>节点部件 ID<input aria-label="模型部件 ID" value={parts}
        placeholder="留空表示导入所有节点" onChange={event => setParts(event.target.value)}/></label>
      <label>体素边长（米）<input aria-label="模型体素边长（米）" type="number" min="0.000001" step="any"
        value={voxelSize} onChange={event => setVoxelSize(event.target.value)}/></label>
      <label>场景物体 ID<input aria-label="场景物体 ID" value={entityId}
        onChange={event => setEntityId(event.target.value)}/></label>
      <button type="submit" disabled={busy || !validImport}>导入并加入场景</button>
      <small>默认选用样例立方体 A002。开放网格作为已观测表面导入。</small>
    </form>
    {frame.cubes.length === 0
      ? <button disabled={busy} onClick={() => void act("generate_stack", { base_version: frame.version, size: 3 },
          "生成 3×3×3 方块堆")}>生成 3×3×3 方块堆</button>
      : <button disabled={busy} onClick={() => void act("select_top", {}, "选中顶层")}>选中顶层</button>}
    <form onSubmit={event => {
      event.preventDefault();
      if (busy || !validMove) return;
      void act("translate", { base_version: frame.version, ids: frame.selection, delta, unit: "m" },
        `移动选区，世界轴位移 (${delta.join(", ")}) m`);
    }}>
      <fieldset disabled={busy || frame.selection.length === 0}>
        <legend>世界轴位移（米）</legend>
        <div className="offsets">{["X", "Y", "Z"].map((axis, index) =>
          <label key={axis}>{axis}<input aria-label={`${axis} 位移（米）`} type="number" step="any"
            required value={offsets[index]} onChange={event => setOffsets(offsets.map((value, i) =>
              i === index ? event.target.value : value))}/></label>)}</div>
        <button disabled={!validMove} type="submit">移动选区</button>
      </fieldset>
    </form>
  </section>;
}

function Workbench({ snapshot, lease, busy, act, importModel, addModel, focusRegion, regionDraft, error, writeTool }: WorkbenchProps) {
  const { state } = snapshot;
  const { tools } = useToolCatalog();
  const writable = lease === "ready";
  const [fileName, setFileName] = useState(documentId === "default" ? "方块堆实验" : "几何文档");
  const [pinned, setPinned] = useState<{ step: number; branch: string; tip: number } | null>(null);
  const [browsedPage, setBrowsedPage] = useState<{ branch: string; start: number } | null>(null);
  const branch = pinned?.branch ?? state.branch;
  const viewingOtherBranch = branch !== state.branch;
  const journal = useJournal();
  const recordedTip = useMemo(() => viewingOtherBranch ? journal.calls.reduce((max, call) => {
    const cursor = call.after;
    return cursor?.branch === branch ? Math.max(max, cursor.tip ?? cursor.head) : max;
  }, 0) : 0, [journal.calls, branch, viewingOtherBranch]);
  const tip = viewingOtherBranch && pinned ? Math.max(pinned.tip, recordedTip) : state.tip;
  const requestedStep = pinned?.step ?? state.head;
  const pageOf = (index: number) => Math.floor((Math.max(1, index) - 1) / pageSize) * pageSize + 1;
  const pageStart = browsedPage?.branch === branch ? Math.min(browsedPage.start, pageOf(tip)) : pageOf(requestedStep);
  const { view, steps, ready, error: readError } = useHistoryView(state.session_id, branch, requestedStep, tip, pageStart);
  const step = view?.step ?? requestedStep;
  const [progress, setProgress] = useState(1);
  const [mode, setMode] = useState<Playback>("stopped");
  const [partLabels, setPartLabels] = useState<ReportedPartLabels>({});
  const [historyRun, setHistoryRun] = useState<HistoryRun | null>(null);
  // The history list is the primary step navigator. Keep the scene player
  // compact until the user asks for detailed step controls.
  const [stepBarExpanded, setStepBarExpanded] = useState(false);
  useEffect(() => {
    setHistoryRun(current => {
      if (!current) return current;
      let changed = false;
      const items = current.items.map(item => {
        if (!item.call) return item;
        const latest = journal.calls.find(call => call.id === item.call!.id);
        if (!latest || latest === item.call) return item;
        changed = true;
        return {...item, call: latest};
      });
      return changed ? {...current, items} : current;
    });
  }, [journal.calls]);
  const [preparing, setPreparing] = useState(false);
  const generation = useRef(0);
  function cancelRun() {generation.current++; setHistoryRun(null); setPreparing(false);}
  const [playbackRun, setPlaybackRun] = useState(0);
  const [drawer, setDrawer] = useState<Drawer>(() => {
    const params = new URLSearchParams(location.search);
    return params.has("call") || params.has("trace_id") ? "calls" : null;
  });
  const [leftPanel, setLeftPanel] = useState<LeftPanel>("history");
  const [rightPanel, setRightPanel] = useState<"calls" | "ai">(() =>
    new URLSearchParams(location.search).has("call") || new URLSearchParams(location.search).has("trace_id")
      ? "calls" : "ai");
  const [traceView, setTraceView] = useState(0);
  const [activeVisualization, setActiveVisualization] = useState<VisualizationReceipt | null>(null);
  const pendingReview = useRef<{ receipt: VisualizationReceipt; finish: (issue?: string) => void } | null>(null);
  const pendingSnapshot = useRef<{ branch: string; step: number; finish: (issue?: string) => void } | null>(null);
  const [reviewIssue, setReviewIssue] = useState("");
  const finishReview = useCallback((receipt: VisualizationReceipt, issue?: string) => {
    if (pendingReview.current?.receipt !== receipt) return;
    pendingReview.current.finish(issue);
    pendingReview.current = null;
    setReviewIssue(issue ?? "");
  }, []);
  function leaveReview() {
    pendingReview.current?.finish("已切换到其他记录");
    pendingSnapshot.current?.finish("已切换到其他记录");
    pendingReview.current = null;
    pendingSnapshot.current = null;
    setActiveVisualization(null);
    setReviewIssue("");
  }
  useEffect(() => () => {
    pendingReview.current?.finish("已离开此工程");
    pendingSnapshot.current?.finish("已离开此工程");
    pendingReview.current = null;
    pendingSnapshot.current = null;
  }, []);
  const reviewSnapshot = activeVisualization?.snapshot;
  const reviewAtStep = ready && view && reviewSnapshot?.branch === view.branch && reviewSnapshot.step === view.step;
  const versionMismatch = reviewAtStep && reviewSnapshot.world_version != null && reviewSnapshot.world_version !== view.frame.version;
  const displayedVisualization = reviewAtStep && !versionMismatch ? activeVisualization : null;
  const reviewedCallId = displayedVisualization?.review_call_id ?? displayedVisualization?.traversal_event?.call_id;
  const reviewedCall = useMemo(() => journal.calls.find(call => call.id === reviewedCallId), [journal.calls, reviewedCallId]);
  const targetLabel = reviewedCall && callTargetLabel(reviewedCall, partLabels);
  useEffect(() => {
    if (!activeVisualization) return;
    if (readError) finishReview(activeVisualization, readError);
    else if (versionMismatch) finishReview(activeVisualization, "快照世界版本与调用回执不符，无法定位几何证据。");
  }, [readError, activeVisualization, versionMismatch, finishReview]);
  useEffect(() => {
    const pending = pendingSnapshot.current;
    if (!pending) return;
    if (readError) {
      pending.finish(readError);
      pendingSnapshot.current = null;
    } else if (ready && view?.branch === pending.branch && view.step === pending.step) {
      pending.finish(undefined);
      pendingSnapshot.current = null;
    }
  }, [ready, view, readError]);
  const [viewChoice, setViewChoice] = useState<"auto" | "source" | "cells" | "mixed">(() => {
    const params = new URLSearchParams(location.search);
    const value = params.get("surface");
    if (value === "source" || value === "cells" || value === "mixed") return value;
    return value === "voxel" || params.has("detail") || params.has("cell_m") ? "cells" : "auto";
  });
  function setSurfaces(show: boolean) { setViewChoice(show ? "source" : "cells"); }
  const modelHasSource = useMemo(() => {
    const cubes = view?.frame.cubes ?? [];
    return cubes.some(c => c.sourceReadable) && cubes.every(c => !c.cellAddress || c.sourceReadable);
  }, [view?.frame.cubes]);
  const surfaces = viewChoice === "source" || (viewChoice === "auto" && modelHasSource);
  const [motion, setMotion] = useState<RotationCall>();
  const [finding, setFinding] = useState<Finding>();
  const automaticMotion = useLatestRotation(branch, requestedStep, viewChoice === "auto" &&
    !pinned && !motion && !finding && mode === "stopped");
  const displayedMotion = motion ?? automaticMotion;
  const findingRegions = useMemo(() => finding ? surfaceRegions(finding) : undefined, [finding]);
  const [motionError, setMotionError] = useState("");
  useEffect(() => {
    const callId = new URLSearchParams(location.search).get("rotation_call");
    if (!callId) return;
    let current = true;
    readRotationCall(Number(callId)).then(call => {
      if (!current) return;
      setMotion(call);
      setSurfaces(true);
      setPinned({ branch: call.branch, step: call.step, tip: call.tip });
    }).catch(reason => { if (current) setMotionError(String(reason)); });
    return () => { current = false; };
  }, []);
  const [compact, setCompact] = useState(() => window.matchMedia("(max-width: 850px)").matches);
  useEffect(() => {
    const media = window.matchMedia("(max-width: 850px)");
    const sync = () => setCompact(media.matches);
    media.addEventListener("change", sync);
    return () => media.removeEventListener("change", sync);
  }, []);
  const progressRef = useRef(1);
  const requestId = useId();
  const active = view?.entry;
  const preview = useMemo(() => view && previewStep(view.frame, view.entry, view.cellSize, progress), [view, progress]);

  function seek(fraction: number) {
    progressRef.current = fraction;
    setProgress(fraction);
  }
  function followHead() {
    cancelRun();
    const url = new URL(location.href);
    for (const key of ["rotation_call", "call", "finding"]) url.searchParams.delete(key);
    history.replaceState(history.state, "", url);
    setFinding(undefined);
    leaveReview();
    setMotion(undefined);
    setMode("stopped");
    setPinned(null);
    setBrowsedPage(null);
    seek(1);
    setDrawer(null);
  }
  function choose(targetStep: number) {
    cancelRun();
    setFinding(undefined);
    leaveReview();
    setMotion(undefined);
    if (!viewingOtherBranch && targetStep === state.head) {
      followHead();
      return;
    }
    setMode("stopped");
    setPinned({ step: targetStep, branch, tip });
    setBrowsedPage(null);
    seek(1);
    setDrawer(null);
  }
  function moveHead(action: "history_undo" | "history_redo") {
    followHead();
    void act(action);
  }
  function viewExecutionPosition(position: ExecutionPosition) {
    cancelRun();
    setFinding(undefined);
    leaveReview();
    setMotion(undefined);
    if (position.branch === state.branch && position.head === state.head) {
      followHead();
      return Promise.resolve();
    }
    setMode("stopped");
    setPinned({ branch: position.branch, step: position.head, tip: position.tip });
    setBrowsedPage(null);
    seek(1);
    setDrawer(null);
    return new Promise<string | undefined>(finish => {
      pendingSnapshot.current = {branch: position.branch, step: position.head, finish};
    });
  }
  function openTrace(traceId: string) {
    void startHistory(traceId);
  }
  function openCall(callId?: string) {
    cancelRun();
    const url = new URL(location.href);
    for (const key of ["trace_id", "rotation_call", "finding", "finding_branch", "finding_step"])
      url.searchParams.delete(key);
    if (callId) url.searchParams.set("call", callId);
    else url.searchParams.delete("call");
    history.replaceState(history.state, "", url);
    setRightPanel("calls");
    if (compact) setDrawer("calls");
    setTraceView(value => value + 1);
  }
  function reviewCallVisualization(visualization: VisualizationReceipt) {
    leaveReview();
    setFinding(undefined);
    setMode("stopped");
    setMotion(undefined);
    seek(1);
    const snapshot = visualization.snapshot;
    if (!snapshot) {
      setReviewIssue("调用回执没有记录可定位的分支和步骤。");
      return Promise.resolve("调用回执没有记录可定位的分支和步骤。");
    }
    const snapshotTip = Math.max(snapshot.step, snapshot.branch === state.branch ? state.tip : 0);
    setPinned(current => {
      // Traversal events from one tool all point to the same historical
      // snapshot. Do not reload the world for every event in that trace.
      if (current?.branch === snapshot.branch && current.step === snapshot.step &&
          current.tip >= snapshotTip) return current;
      return {branch: snapshot.branch, step: snapshot.step,
        tip: Math.max(snapshotTip, current?.branch === snapshot.branch ? current.tip : 0)};
    });
    setBrowsedPage(null);
    if (visualization.motion && snapshot) {
      const saved = visualization.motion;
      setSurfaces(true);
      setMotion({id: saved.call_id, branch: snapshot.branch, step: snapshot.step,
        tip: snapshotTip,
        focus_angle_deg: visualization.focus_angle_deg,
        args: {moving: saved.moving, obstacles: saved.obstacles, pivot_m: saved.pivot_m, axis: saved.axis,
          reference_angle_deg: saved.reference_angle_deg, angle_range_deg: saved.angle_range_deg,
          branch: snapshot.branch, step: snapshot.step},
        result: saved});
    } else {
      setMotion(undefined);
      setSurfaces(false);
    }
    // Each selection owns its render acknowledgment, even when revisiting the same call.
    const receipt = {...visualization};
    return new Promise<string | undefined>(finish => {
      const timer = window.setTimeout(() => finishReview(receipt, "三维场景未能在 3 秒内确认本步。"), 3000);
      pendingReview.current = {receipt, finish: issue => {window.clearTimeout(timer); finish(issue);}};
      setActiveVisualization(receipt);
    });
  }
  function play(mode: "single", restart = false) {
    cancelRun();
    leaveReview();
    setFinding(undefined);
    setMotion(undefined);
    if (restart || progressRef.current >= 1) seek(0);
    setPinned({ step, branch, tip });
    setStepBarExpanded(true);
    setMode(mode);
    setDrawer(null);
  }
  useEffect(() => {
    if (mode === "stopped" || !ready) return;
    let frame = 0;
    const startProgress = progressRef.current;
    const startTime = performance.now();
    // Instant calls show their result immediately. In sequence mode dwell briefly for reading.
    const duration = active?.animated ? durationMs : 650;
    const tick = (now: number) => {
      const fraction = Math.min(1, startProgress + (now - startTime) / duration);
      seek(fraction);
      if (fraction < 1) frame = requestAnimationFrame(tick);
      else setMode("stopped");
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [step, active?.animated, branch, tip, ready, mode, playbackRun]);
  async function startHistory(traceId?: string, fromCall?: number) {
    const token = ++generation.current;
    setPreparing(true);
    setMode("stopped");
    try {
      const items: HistoryItem[] = [];
      const addOperation = (call: typeof journal.calls[number] | undefined, position: {branch: string; step: number},
        edit?: Summary) => {
        if (!call && !edit) return;
        const snapshot = call?.visualization?.snapshot;
        const startedAt = call ? Date.parse(call.started_at) : Number.NaN;
        items.push({id: call ? `call-${call.id}` : `step-${position.branch}-${position.step}`,
          kind: "operation", timestamp: Number.isFinite(startedAt) ? startedAt : position.step,
          branch: snapshot?.branch ?? call?.after?.branch ?? position.branch,
          step: snapshot?.step ?? call?.after?.head ?? position.step, call, edit});
      };
      if (traceId) {
        for (const call of journal.calls.filter(c => c.trace_id === traceId)) {
          const position = call.visualization?.snapshot
            ? {branch: call.visualization.snapshot.branch, step: call.visualization.snapshot.step}
            : call.after ? {branch: call.after.branch, step: call.after.head} : {branch, step};
          const recorded = isEdit(call) ? (call.result as {step: Summary}).step : undefined;
          addOperation(call, position, recorded);
        }
      } else {
        let summaries = steps;
        if (steps.length !== tip) {
          summaries = [];
          for (let start = 1; start <= tip; start += 100) {
            const limit = Math.min(100, tip - start + 1);
            const {result} = await callTool<{steps: Summary[]}>("history_read", {limit, before_step: start + limit},
              {branch, session_id: state.session_id, backgroundSync: true});
            if (token !== generation.current) return;
            summaries.push(...result.steps);
          }
        }
        const {initial, rows} = stepHistory(journal.calls, branch, summaries);
        for (const row of [initial, ...rows]) {
          if (!fromCall && row.step < step) continue;
          if (row.step) addOperation(row.commit, {branch, step: row.step}, summaries[row.step - 1]);
          for (const call of [...row.inherited, ...row.calls].filter(c => c.status !== "running")) {
            const snapshot = call.visualization?.snapshot;
            addOperation(call, snapshot
              ? {branch: snapshot.branch, step: snapshot.step}
              : {branch: row.origin, step: row.step});
          }
        }
      }
      if (token !== generation.current) return;
      const operations: ReplayOperation<HistoryItem>[] = items.map((item, index) => ({
        id: item.id ?? `operation-${index}`,
        timestamp: Number.isFinite(item.timestamp) ? item.timestamp! : index,
        traceId: item.call?.trace_id,
        position: {branch: item.branch, step: item.step},
        before: item.call?.before ? {branch: item.call.before.branch, step: item.call.before.head} : undefined,
        value: item,
      }));
      const traceIds = new Set(operations.map(operation => operation.traceId)
        .filter((value): value is string => !!value));
      if (traceId) traceIds.add(traceId);
      if (token !== generation.current) return;
      // Show recorded operations as soon as the history is ready. Loading all AI
      // stage notes can be much slower than loading the operation records, and
      // must not make the playback button appear frozen.
      const timeline = mergeReplayTimeline(operations, [], {branch, step}, traceId).map(entry =>
        entry.kind === "agent"
          ? {id: entry.id, kind: "agent" as const, timestamp: entry.timestamp,
              branch: entry.position.branch, step: entry.position.step, agentEvent: entry.event}
          : {...entry.value, id: entry.id, kind: "operation" as const, timestamp: entry.timestamp});
      const index = fromCall ? timeline.findIndex(i => i.kind === "operation" && i.call?.id === fromCall) : 0;
      if (!timeline.length || index < 0) {setReviewIssue("当前范围没有已完成的可回放操作。"); return;}
      leaveReview();
      setFinding(undefined); setMotion(undefined);
      setHistoryRun({items: timeline, index, playing: !fromCall, replay: token, finished: false,
        followLive: false, liveAvailable: false, traceScope: traceId});
      setDrawer(null);
      // Hydrate AI commentary after the operation timeline is visible. The
      // normal live-follow effect takes over once these notes have arrived.
      if (traceIds.size) {
        void readReplayNotes([...traceIds]).then(agentReplay => {
          if (token !== generation.current) return;
          setHistoryRun(current => {
            if (!current || current.replay !== token) return current;
            const hydrated = mergeReplayTimeline(operations, agentReplay.events,
              {branch, step}, traceId).map(entry => entry.kind === "agent"
                ? {id: entry.id, kind: "agent" as const, timestamp: entry.timestamp,
                    branch: entry.position.branch, step: entry.position.step, agentEvent: entry.event}
                : {...entry.value, id: entry.id, kind: "operation" as const, timestamp: entry.timestamp});
            const currentId = current.items[current.index]?.id;
            const hydratedIndex = currentId ? hydrated.findIndex(item => item.id === currentId) : -1;
            return {...current, items: hydrated,
              index: hydratedIndex >= 0 ? hydratedIndex : Math.min(current.index, hydrated.length - 1),
              followLive: !fromCall && agentReplay.running, liveAvailable: agentReplay.running};
          });
        }).catch(() => {
          // Recorded tool operations remain playable if commentary is unavailable.
        });
      }
    } catch (failure) {
      if (token === generation.current) setReviewIssue(String(failure));
    } finally {if (token === generation.current) setPreparing(false);}
  }
  function runPlaying(playing: boolean) {
    setHistoryRun(r => r && {...r, index: playing && r.finished ? 0 : r.index,
      replay: r.replay + (playing && r.finished ? 1 : 0), finished: false, playing,
      followLive: playing && r.liveAvailable});
  }
  useEffect(() => {
    if (!historyRun?.followLive) return;
    const replay = historyRun.replay;
    const controller = new AbortController();
    const traceIds = new Set(journal.calls.map(call => call.trace_id).filter((value): value is string => !!value));
    for (const item of historyRun.items) {
      if (item.agentEvent?.trace_id) traceIds.add(item.agentEvent.trace_id);
      if (item.call?.trace_id) traceIds.add(item.call.trace_id);
    }
    if (!traceIds.size) return () => controller.abort();
    let timer: number | undefined;
    async function refresh() {
      try {
        const agentReplay = await readReplayNotes([...traceIds], controller.signal);
        if (controller.signal.aborted) return;
        setHistoryRun(current => {
          if (!current || current.replay !== replay) return current;
          const operations: ReplayOperation<HistoryItem>[] = current.items.filter(item => !item.agentEvent)
            .map((item, index) => ({id: item.id ?? `operation-${index}`,
              timestamp: Number.isFinite(item.timestamp) ? item.timestamp! : index,
              traceId: item.call?.trace_id, position: {branch: item.branch, step: item.step},
              before: item.call?.before ? {branch: item.call.before.branch, step: item.call.before.head} : undefined,
              value: item}));
          const timeline = mergeReplayTimeline(operations, agentReplay.events,
            {branch: current.items[current.index]?.branch ?? branch, step: current.items[current.index]?.step ?? step},
            current.traceScope)
            .map(entry => entry.kind === "agent"
              ? {id: entry.id, kind: "agent" as const, timestamp: entry.timestamp,
                  branch: entry.position.branch, step: entry.position.step, agentEvent: entry.event}
              : {...entry.value, id: entry.id, kind: "operation" as const, timestamp: entry.timestamp});
          const currentId = current.items[current.index]?.id;
          const index = currentId ? timeline.findIndex(item => item.id === currentId) : -1;
          const appended = timeline.length > current.items.length;
          const resume = !!(current.finished && current.followLive && agentReplay.running && appended);
          return {...current, items: timeline, index: index >= 0 ? index : current.index,
            playing: resume || current.playing, finished: resume ? false : current.finished,
            liveAvailable: agentReplay.running};
        });
        if (agentReplay.running && !controller.signal.aborted)
          timer = window.setTimeout(refresh, 1200);
      } catch {
        if (!controller.signal.aborted) timer = window.setTimeout(refresh, 3000);
      }
    }
    void refresh();
    return () => {controller.abort(); if (timer !== undefined) window.clearTimeout(timer);};
  }, [historyRun?.replay, historyRun?.followLive, journal.calls]);
  function finishItem(issue?: string) {
    if (issue) setReviewIssue(issue);
    setHistoryRun(r => {
      if (!r) return null;
      if (issue) return {...r, playing: false};
      if (r.index + 1 === r.items.length) return {...r, playing: false, finished: true};
      return {...r, index: r.index + 1};
    });
  }
  function showEdit(item: HistoryItem) {
    leaveReview(); setFinding(undefined); setMotion(undefined); seek(item.agentEvent ? 1 : 0);
    setPinned({branch: item.branch, step: item.step, tip: item.branch === state.branch ? state.tip :
      Math.max(item.step, ...historyRun!.items.filter(i => i.branch === item.branch).map(i => i.step))});
    setBrowsedPage(null);
  }
  useEffect(() => {
    if (!drawer) return;
    const dismiss = (event: KeyboardEvent) => { if (event.key === "Escape") setDrawer(null); };
    window.addEventListener("keydown", dismiss);
    return () => window.removeEventListener("keydown", dismiss);
  }, [drawer]);

  if (!view || !preview) return <main className="log-observer"><h1>AnGrid 几何工作台</h1>
    <p role="status">{readError || "正在读取步骤…"}</p><ExecutionLog visible/></main>;
  const current = view.frame;
  const { cubes, ghosts } = preview;
  const atEditableStep = writable && !pinned && mode === "stopped" && progress === 1
    && view.branch === state.branch && view.step === state.head;
  const canEdit = atEditableStep && !busy && ready;
  const canFocus = writable && state.region_focus !== undefined && ready && mode === "stopped" && progress === 1;
  const entityCount = new Set(cubes.map(cube => cube.entityId ?? cube.id)).size;
  const { title: activeTitle, icon: ActiveIcon } = active ? describe(active) : { title: "初始状态", icon: Cuboid };
  return <div className="app">
    <header className="topbar">
      <div className="brand"><span className="brand-mark"><Boxes size={24}/></span><strong>AnGrid</strong></div>
      <span className="top-divider"/><a className="library-back" href="/" aria-label="返回工程列表">工程列表</a>
      <DocumentFiles onName={setFileName}/>
      <div className="top-end"><span className="local-status"><i/>本地会话</span>
        <label className="branch"><GitBranch size={14}/>
          <select aria-label="切换分支" value={state.branch} disabled={busy || !writable}
            onChange={e => { followHead(); void act("history_switch", { branch: e.target.value }); }}>
            {state.branches.map(branch => <option key={branch} value={branch}>{branch}</option>)}</select></label></div>
    </header>
    <main>
      <div className="headline"><div className="headline-left"><h1>{fileName}</h1>
        <div className="file">执行位置 · 第 {state.head} 步{pinned &&
          <button className="return-head" onClick={followHead}>返回当前步骤</button>}</div></div>
        <div className="headline-stats"><span><Box size={15}/><b>{entityCount}</b> 个物体</span>
          <span><Scan size={15}/><b>{current.selection.length}</b> 个选中</span></div>
      </div>
      {!writable && <p className="lease-status" role="status" aria-label="工程编辑状态">{lease === "in_use"
        ? "只读浏览 · 该工程已在另一个页面中打开。编辑页面关闭后可在此继续编辑。"
        : "只读浏览 · 正在连接工程服务并确认编辑权…"}</p>}
      {(error || readError || motionError || reviewIssue) && <p className="session-error" role="alert">{error || readError || motionError || reviewIssue}</p>}
      <div className="workbench">
        {drawer && <button className="scrim" aria-label="关闭面板" onClick={() => setDrawer(null)}/>}
        <aside aria-label="工作台侧栏" className={`sidebar history ${drawer === "history" ? "open" : ""}`}>
          <div className="panel-heading left-panel-heading">
            <div className="left-panel-tabs" role="tablist" aria-label="工作台侧栏">
              <button role="tab" aria-label="操作历史" aria-selected={leftPanel === "history"} onClick={() => setLeftPanel("history")}>
                <History size={15}/>历史</button>
              <button role="tab" aria-label="世界参数" aria-selected={leftPanel === "world"} onClick={() => setLeftPanel("world")}>
                <Cuboid size={15}/>世界</button>
              <button role="tab" aria-label="工具调用" aria-selected={leftPanel === "tools"} onClick={() => setLeftPanel("tools")}>
                <Code2 size={15}/>工具</button>
            </div>
            {leftPanel === "history" && <span className="count">{tip}</span>}
            <button className="close" aria-label="关闭工作台侧栏" onClick={() => setDrawer(null)}><X/></button>
          </div>
          {leftPanel === "history" && <div className="history-main-content">
          <QuestionCoverage />
          <div className="history-actions" role="group" aria-label="更改执行位置">
            <button aria-label="撤销" disabled={!writable || busy || !state.can_undo} onClick={() => moveHead("history_undo")}>
              <Undo2 size={15}/><span>撤销{state.undo_step && <small>第 {state.undo_step.step} 步 · {toolTitle(tools, state.undo_step.tool, describe(state.undo_step).title)}</small>}</span></button>
            <button aria-label="重做" disabled={!writable || busy || !state.can_redo} onClick={() => moveHead("history_redo")}>
              <Redo2 size={15}/><span>重做{state.redo_step && <small>第 {state.redo_step.step} 步 · {toolTitle(tools, state.redo_step.tool, describe(state.redo_step).title)}</small>}</span></button>
          </div>
          {tip > pageSize && <nav className="history-actions" aria-label="历史分页">
            <button disabled={pageStart <= 1} onClick={() => setBrowsedPage({ branch, start: pageStart - pageSize })}>较早一页</button>
            <button disabled={pageStart + pageSize > tip} onClick={() => setBrowsedPage({ branch, start: pageStart + pageSize })}>较晚一页</button>
          </nav>}
          <RecentCallHistory branch={branch} steps={steps} journal={journal} labels={partLabels} selected={historyRun?.items[historyRun.index].call?.id}
            showPreparation={pageStart === 1} onOpenCall={id => void startHistory(undefined, Number(id))}
            onReceipt={openCall} onOpenLog={() => openCall()} renderStep={(s, editDetail) => {
            const { title, icon: Icon } = describe(s);
            const intent = editIntent(s, toolTitle(tools, s.tool, title));
            return <button className="history-row" aria-current={step === s.step ? "step" : undefined} onClick={() => choose(s.step)}>
              <span className="step-marker" title={`世界状态步骤 ${s.step}`}>{String(s.step).padStart(2, "0")}</span>
              <span className="row-body"><small className="history-edit-category">{intent.category}</small>
                <strong>{intent.title}</strong>
                {editDetail && <small>{editDetail}</small>}
                {s.source_message && <small className="history-edit-intent">{s.source_message}</small>}
                <small>{detail(s)}</small>
                {!viewingOtherBranch && s.step === state.head && <small className="head-marker">执行位置</small>}
                {!viewingOtherBranch && s.step > state.head && <small>已撤销</small>}</span><Icon size={16}/></button>;
          }}/>
          <button className="sequence" disabled={!journal.loaded || preparing || !ready} onClick={() => historyRun ?
            runPlaying(!historyRun.playing) : void startHistory()}>
            {historyRun?.playing ? <Pause size={16}/> : <ListVideo size={17}/>}
            {preparing ? "正在读取操作…" : historyRun ? historyRun.playing ? "暂停连续播放" : historyRun.finished ? "重新播放过程" : "继续过程回放" : "从当前步骤开始回放"}</button>
          {pinned ? <button className="sequence" onClick={followHead}>{writable ? "返回执行位置进行编辑" : "返回执行位置"}</button>
            : null}
          </div>}
          {leftPanel === "tools" && <div className="tools-main-content">
            {!pinned && <GeometryControls frame={current} busy={!canEdit} act={act} importModel={importModel}/>}
            {pinned && <button className="sequence" onClick={followHead}>{writable ? "返回执行位置进行编辑" : "返回执行位置"}</button>}
          {mode === "stopped" && <div hidden={!ready}><GeometryTools frame={current} snapshot={snapshot} branch={view.branch}
            step={step} canEdit={atEditableStep && ready} busy={busy || !ready} act={act} addModel={addModel}
            focusRegion={canFocus ? focusRegion : undefined}/></div>}
          {ready && mode === "stopped" && progress === 1 && <QueryPrecision sessionId={state.session_id}
            branch={view.branch} step={step}
            cellSize={view.cellSize} frame={current}/>}
          <CatalogConsole snapshot={snapshot} branch={view.branch} step={step} canEdit={canEdit} writeTool={writeTool} frame={current}/>
          </div>}
          {leftPanel === "world" && <div className="world-main-content">
          <div className="world-meta"><h3><Cuboid size={15}/>世界参数</h3><dl>
            <div><dt>世界版本</dt><dd>v{current.version}</dd></div>
            <div><dt>格宽</dt><dd>{view.cellSize} m</dd></div>
            <div><dt>向上轴</dt><dd>+Z</dd></div>
            <div><dt>分支</dt><dd>{view.branch}</dd></div>
            <div><dt>执行步骤</dt><dd>{step} / {tip}</dd></div>
            <div><dt>场景实体</dt><dd>{entityCount}</dd></div>
            <div><dt>选中实体</dt><dd>{current.selection.length}</dd></div></dl></div>
          </div>}
        </aside>
        <section className="center" aria-label="场景与回放">
          <div className="viewport-head"><h2><Box size={17}/>三维场景</h2>
            <button type="button" className="view-mode" aria-pressed={surfaces} disabled={mode !== "stopped"}
              onClick={() => setViewChoice(surfaces ? "cells" : modelHasSource ? "auto" : "source")}>{surfaces ? "查看立方格" : "查看源曲面"}</button>
            <ViewCapture sessionId={state.session_id} branch={view.branch} step={step} entities={current.entities ?? []}/>
            {!surfaces && !displayedVisualization && <div className="legend"><span><i/>实体</span><span><i/>选区</span></div>}
          <div className="mobile-nav"><button aria-label="打开操作历史" onClick={() => { setLeftPanel("history"); setDrawer("history"); }}><History size={17}/></button>
              <button aria-label="打开工程 AI" onClick={() => { setRightPanel("ai"); setDrawer("ai"); }}><Bot size={17}/></button>
              <button aria-label="打开调用记录" onClick={() => { setRightPanel("calls"); setDrawer("calls"); }}><MessageSquare size={17}/></button></div>
          </div>
          {surfaces ? <SurfaceViewport key={state.session_id + "/" + view.branch}
            visualization={displayedVisualization} onReviewReady={finishReview}
            sessionId={state.session_id} branch={view.branch} step={view.step} cellSize={view.cellSize}
            cubes={current.cubes} preview={!displayedMotion && progress < 1 ? preview.cubes : undefined}
            focus={ready && progress === 1 && state.region_focus?.branch === view.branch &&
              state.region_focus.step === view.step && state.region_focus.world_version === current.version ? state.region_focus : null}
            onPick={canFocus && !busy ? id => { void focusRegion({branch: view.branch, step: view.step, address: id ? {entity_id: id} : null}); } : undefined}
            onSelect={canEdit ? id => void act("select_ids", { ids: [id] }, "点选并选中整个物体") : undefined}
            motion={(!activeVisualization || displayedVisualization) && displayedMotion?.branch === view.branch && displayedMotion.step === view.step ? displayedMotion : undefined}
            regions={finding?.branch === view.branch && finding.step === view.step ? findingRegions : undefined}
            empty={!current.cubes.length} prefetchStep={step < tip ? step + 1 : undefined}/>
          : <RegionViewport cubes={cubes} ghosts={ghosts} cellSize={view.cellSize} version={current.version} frame={current} act={act} targetLabel={targetLabel}
            visualization={displayedVisualization} onReviewReady={finishReview}
            mixedSurface={viewChoice === "mixed"} onMixedSurfaceChange={value => setViewChoice(value ? "mixed" : "cells")}
            branch={view.branch} step={view.step} shared={state.region_focus} draft={regionDraft}
            showSnapshot={ready && mode === "stopped" && progress === 1}
            canFocus={canFocus && (!busy || !!regionDraft)}
            canEdit={canEdit} publish={focusRegion}
            selectEntity={id => void act("select_ids", { ids: [id] }, "点选并选中整个物体")}/>}
          {historyRun ? <HistoryPlayback key={historyRun.replay} run={historyRun} labels={partLabels} step={step} tip={tip} animated={!!active?.animated} ready={ready &&
            view.branch === historyRun.items[historyRun.index].branch && view.step === historyRun.items[historyRun.index].step}
            onEdit={showEdit} onProgress={seek} show={reviewCallVisualization} onPlaying={runPlaying}
            onReceipt={openCall} onIndex={index => setHistoryRun(r => r && {...r, index, finished: false})} onFinish={finishItem} onClose={followHead}/> :
          <div className={`player ${stepBarExpanded ? "player-expanded" : "player-collapsed"}`}>
            <div className="player-header"><strong><ActiveIcon size={16}/>{active ? toolTitle(tools, active.tool, activeTitle) : activeTitle}</strong>
              <div className="player-header-actions">
                <span className="player-status">{viewingOtherBranch && `浏览分支 ${branch} · `}{active?.animated ? `${Math.round(progress * 100)}%` : active ? "瞬时结果" : ""}</span>
                {!stepBarExpanded && active?.animated && <button className="player-quick-play" aria-label="播放本步" title="播放本步" disabled={!ready}
                  onClick={() => play("single")}><Play size={13} fill="currentColor"/></button>}
                <span className="step-count">步骤 {step} / {tip}</span>
                <button className="player-toggle" aria-expanded={stepBarExpanded} aria-label={stepBarExpanded ? "收起步骤控制" : "展开步骤控制"}
                  onClick={() => setStepBarExpanded(value => !value)}>{stepBarExpanded ? "收起" : "步骤控制"}</button>
              </div>
            </div>
            {stepBarExpanded && <>
              {active?.animated && <input aria-label="本步进度" type="range" min="0" max="100" step="1"
                style={{background: `linear-gradient(to right, var(--green) ${progress*100}%, #e1e7e5 ${progress*100}%)`}}
                value={Math.round(progress * 100)} onChange={e => { setMode("stopped"); setPinned({ step, branch, tip }); seek(+e.target.value / 100); }}/>}
              <div className="player-nav">
                <button aria-label="上一步" title="上一步" disabled={!step || !ready} onClick={() => choose(step - 1)}><ChevronLeft size={17}/></button>
                <button className="play" aria-label={mode === "stopped" ? "播放本步" : "暂停播放"} disabled={!active?.animated && mode === "stopped"}
                onClick={() => mode === "stopped" ? play("single") : setMode("stopped")}>
                  {mode === "stopped" ? <Play size={15} fill="currentColor"/> : <Pause size={15}/>}</button>
                <button aria-label="下一步" title="下一步" disabled={step === tip || !ready} onClick={() => choose(step + 1)}><ChevronRight size={17}/></button>
                {active?.animated && <button className="replay" title="从头重播本步" aria-label="从头重播本步" onClick={() => {
                  seek(0); setPinned({ step, branch, tip });
                  setPlaybackRun(v => v + 1); setStepBarExpanded(true); setMode("single");
                }}><RotateCcw size={15}/></button>}
                <small>{active?.animated ? `${(2 * progress).toFixed(1)} / 2.0 s` : "查看结果"}</small>
              </div>
            </>}
          </div>}
        </section>
        <aside aria-label="工程 AI 与调用记录" className={`sidebar calls ${drawer === "calls" || drawer === "ai" ? "open" : ""}`}>
          <div className="panel-heading right-panel-heading">
            <div className="right-panel-tabs" role="tablist" aria-label="工程侧栏">
              <button role="tab" aria-selected={rightPanel === "ai"} onClick={() => {
                setRightPanel("ai"); if (compact) setDrawer("ai");
              }}><Bot size={15}/>工程 AI</button>
              <button role="tab" aria-selected={rightPanel === "calls"} onClick={() => {
                setRightPanel("calls"); if (compact) setDrawer("calls");
              }}><MessageSquare size={15}/>调用记录</button>
            </div>
            <button className="close" aria-label="关闭侧栏" onClick={() => setDrawer(null)}><X/></button>
          </div>
          <AgentChat enabled={rightPanel === "ai" && (!compact || drawer === "ai")} onOpenTrace={openTrace} onLabels={setPartLabels}/>
          <div className="call-content" hidden={rightPanel !== "calls"}>
            <ProjectFindings sessionId={state.session_id} revision={state.revision} open={item => {
              cancelRun();
              setFinding(item); setMotion(undefined); leaveReview(); setSurfaces(true); setMode("stopped"); seek(1);
              setPinned({branch: item.branch, step: item.step, tip: item.branch === state.branch ? state.tip : item.step});
              setBrowsedPage(null); setDrawer(null);
              const url = new URL(location.href);
              url.searchParams.set("finding", item.id);
              url.searchParams.set("finding_branch", item.branch);
              url.searchParams.set("finding_step", String(item.step));
              url.searchParams.delete("call"); url.searchParams.delete("rotation_call");
              history.replaceState(history.state, "", url);
            }}/>
            <ExecutionLog key={traceView} visible={rightPanel === "calls" && (!compact || drawer === "calls")} onPosition={viewExecutionPosition}
              onPlayTrace={traceId => void startHistory(traceId)} externalPlayback={!!historyRun} onLinkedSnapshot={setPinned}
              onVisualization={receipt => {cancelRun(); return reviewCallVisualization(receipt);}}/>
            <h3><Code2 size={15}/>本页历史步骤</h3>
            <div className="tool-list">{steps.map(s =>
              <button key={s.step} aria-current={s.step === active?.step ? "step" : undefined} onClick={() => choose(s.step)}>
                {s.status === "failed" ? <X size={13}/> : <Check size={13}/>}<code>{toolTitle(tools, s.tool)}</code><ChevronRight size={13}/></button>)}</div>
            {active ? <><h3><Layers3 size={15}/>第 {step} 步 · 记录详情</h3>
            {active.source_message && <><h3><UserRound size={14}/>来源指令</h3><blockquote>{active.source_message}</blockquote></>}
            <dl className="details">
              <div><dt>执行状态</dt><dd>{active.status === "ok" ? "成功" : "失败"}</dd></div>
              <div><dt>命中实体</dt><dd>{active.hit_ids.length}</dd></div>
              {active.refinement && <div><dt>局部细化</dt>
                <dd>细分 {active.refinement.splits} 格 · 未决 {active.refinement.unresolved} 格</dd></div>}
              <div><dt>版本变化</dt><dd>v{active.version_before} → v{active.version_after}</dd></div></dl>
            {active.error && <p>{active.error}</p>}
            <details key={active.step} className="arguments"><summary aria-controls={requestId}>查看实参</summary>
              <pre id={requestId}>{JSON.stringify(active.args, null, 2)}</pre></details>
            </> : <p>当前正在查看初始状态。</p>}
          </div>
        </aside>
      </div>
      <footer><span><Axis3d size={15}/>世界坐标系 · 米</span></footer>
    </main>
  </div>;
}

function App() {
  const lease = useEditorLease();
  const { snapshot, connectionError, actionError, busy, act, writeTool, importModel, addModel, focusRegion, regionDraft } =
    useSession(lease === "ready");
  if (invalidProjectPath) {
    return <main><h1>AnGrid 几何工作台</h1><p role="alert">工程地址无效，请检查工程 ID。</p><a href="/">返回工程列表</a></main>;
  }
  if (!snapshot) return <main className="log-observer"><h1>AnGrid 几何工作台</h1>
    <a href="/">返回工程列表</a>
    <p role="status">{connectionError ? `正在重连本地会话 · ${connectionError}` : "正在读取本地会话…"}</p>
    <ExecutionLog visible/></main>;
  return <Workbench key={snapshot.state.session_id} snapshot={snapshot} lease={lease} busy={busy || !!connectionError} act={act}
    writeTool={writeTool}
    importModel={importModel} addModel={addModel} focusRegion={focusRegion} regionDraft={regionDraft}
    error={connectionError ? `会话连接中断 · ${connectionError}` : actionError}/>;
}

createRoot(document.getElementById("root")!).render(isLibraryPage ? <DocumentFiles home/> : <ToolCatalogProvider><App/></ToolCatalogProvider>);
