import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import type { SegmentOption } from "../components/ui/segmented-control-clean";
import { Button } from "../components/ui/button-clean";
import { IconButton } from "../components/ui/icon-button-clean";
import { GradientText } from "../components/ui/gradient-text";
import { GradientFloor } from "../components/ui/gradient-floor";
import { TextReveal } from "../components/ui/text-reveal";
import { NumberTicker } from "../components/ui/number-ticker";
import { Badge } from "../components/ui/badge-clean";
import { Separator } from "../components/ui/separator-clean";
import { SidebarSection } from "../components/ui/sidebar-section";
import { EditorShellFlat } from "../components/ui/editor-shell-flat";
import { ViewportControlsHost } from "../features/viewport/ViewportControlsHost";
import { ArrowUpFromLine, Box, Boxes, Check, ChevronLeft, ChevronRight,
  Bot, Code2, Cuboid, GitBranch, History, Layers3, ListVideo, MessageSquare,
  PanelLeft, PanelRight, Pause, Play, Redo2, RotateCcw, Scan, Square, Undo2, UserRound, Video, X } from "lucide-react";
import RegionViewport from "../features/viewport/RegionFocus";
import AssetObservationViewport from "../features/viewport/AssetObservationViewport";
import SurfaceViewport, { readRotationCall, useLatestRotation, type RotationCall } from "../features/viewport/SurfaceViewport";
import MaterialViewport from "../features/viewport/MaterialViewport";
import CatalogConsole, { type WriteTool } from "../features/tools/CatalogConsole";
import DocumentFiles from "../features/documents/DocumentFiles";
import { documentAgentUrl, documentId, invalidProjectPath, isLibraryPage } from "../api/documents";
import { useEditorLease, type EditorLeaseStatus } from "../features/documents/editorLease";
import ViewCapture from "../features/viewport/ViewCapture";
import QueryPrecision from "../features/geometry/QueryPrecision";
import GeometryTools from "../features/geometry/GeometryTools";
import ExecutionLog, { type ExecutionPosition } from "../features/history/ExecutionLog";
import { AgentSessionProvider, useAgentSession } from "../features/agent/agentSession";
import { useTaskBrief } from "../features/agent/TaskBriefPanel";
import AgentChat from "../features/agent/AgentChat";
import QuestionCoverage from "../features/agent/QuestionCoverage";
import RecentCallHistory, { stepHistory, useJournal } from "../features/history/RecentCallHistory";
import HistoryPlayback, { type HistoryItem, type HistoryRun } from "../features/history/HistoryPlayback";
import TaskLogicGraph from "../features/history/TaskLogicGraph";
import { useReplayVideo } from "../features/history/useReplayVideo";
import { callTargetLabel, type ReportedPartLabels } from "../features/history/spatialReview";
import ProjectFindings, { surfaceRegions, type Finding } from "../features/history/ProjectFindings";
import { previewStep, type Frame } from "../model/replay";
import type { VisualizationReceipt } from "../model/visualization";
import type { ReplayAgentEvent } from "../features/history/replayTimeline";
import { operationItem, recordedEdit, timelineItems, updateRunTimeline } from "../features/history/runTimeline";
import { callTool, pageSize, useHistoryView, useSession, type RegionRequest, type Summary, type ToolAction, type Snapshot } from "../api/session";
import { ToolCatalogProvider, operationTitle, toolTitle, useToolCatalog } from "../features/tools/toolCatalog";
import "./style.css";
import "./editor.css";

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
  translate: { title: "移动对象", icon: ArrowUpFromLine },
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
type Playback = "stopped" | "single";
type Drawer = "left" | "right" | null;
type LeftPanel = "history" | "tools";
type RightPanel = "ai" | "calls";

const leftPanelOptions: SegmentOption<LeftPanel>[] = [
  { value: "history", label: "历史", ariaLabel: "操作历史", icon: <History/>, controls: "panel-history" },
  { value: "tools", label: "工具", ariaLabel: "工具调用", icon: <Code2/>, controls: "panel-tools" },
];
const rightPanelOptions: SegmentOption<RightPanel>[] = [
  { value: "ai", label: "工程 AI", ariaLabel: "工程 AI", icon: <Bot/>, controls: "panel-ai" },
  { value: "calls", label: "调用记录", ariaLabel: "调用记录", icon: <MessageSquare/>, controls: "panel-calls" },
];

function PanelRail<T extends string>({ side, options, active, open, onToggle }: {
  side: "left" | "right"; options: SegmentOption<T>[]; active: T; open: boolean; onToggle: (panel: T) => void;
}) {
  return <nav className={`editor-rail editor-rail-${side}`} aria-label={side === "left" ? "场景工具" : "工程助手"}>
    {options.map(option => {
      const expanded = open && active === option.value;
      const label = `${expanded ? "收起" : "打开"}${option.ariaLabel}`;
      return <button key={option.value} type="button" aria-label={label} title={label}
        aria-expanded={expanded} aria-controls={`editor-${side}-panel`} onClick={() => onToggle(option.value)}>
        {option.icon}<span>{option.label}</span>
      </button>;
    })}
  </nav>;
}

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
  const {state: agentSession} = useAgentSession();
  const taskBrief = useTaskBrief();
  const latestAgentTrace = useMemo(() => {
    const traces = new Set([...(agentSession?.turns ?? []).map(turn => turn.trace_id),
      ...(agentSession?.events ?? []).map(event => event.trace_id).filter(Boolean)]);
    for (let index = journal.calls.length - 1; index >= 0; index--) {
      const trace = journal.calls[index].trace_id;
      if (trace && traces.has(trace)) return trace;
    }
  }, [journal.calls, agentSession]);
  const latestRecordedTrace = useMemo(() => {
    for (let i = journal.calls.length - 1; i >= 0; i--) {
      const trace = journal.calls[i].trace_id;
      if (trace) return trace;
    }
  }, [journal.calls]);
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
  const [presentedItem, setPresentedItem] = useState<HistoryItem>();
  const [flashPlayback, setFlashPlayback] = useState(false);
  const video = useReplayVideo();
  const [videoTarget, setVideoTarget] = useState<{kind: "history"; replay: number} |
    {kind: "sweep"; callId: number; token: number} | null>(null);
  // The history list is the primary step navigator. Keep the scene player
  // compact until the user asks for detailed step controls.
  const [stepBarExpanded, setStepBarExpanded] = useState(false);
  const [preparing, setPreparing] = useState(false);
  const generation = useRef(0);
  function cancelRun() {generation.current++; setHistoryRun(null); setPreparing(false);}
  const [playbackRun, setPlaybackRun] = useState(0);
  const [linkedCall] = useState(() => {
    const params = new URLSearchParams(location.search);
    return params.has("call") || params.has("trace_id");
  });
  const [drawer, setDrawer] = useState<Drawer>(linkedCall ? "right" : null);
  const [desktopLeft, setDesktopLeft] = useState(true);
  const [desktopRight, setDesktopRight] = useState(true);
  const [leftPanel, setLeftPanel] = useState<LeftPanel>("history");
  const [rightPanel, setRightPanel] = useState<RightPanel>(linkedCall ? "calls" : "ai");
  const [controlsHost, setControlsHost] = useState<HTMLDivElement | null>(null);
  const [traceView, setTraceView] = useState(0);
  const [activeVisualization, setActiveVisualization] = useState<VisualizationReceipt | null>(null);
  const [pathEndDrawn, setPathEndDrawn] = useState<VisualizationReceipt | null>(null);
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
  const [compact, setCompact] = useState(() => window.matchMedia("(max-width: 1023px)").matches);
  const leftOpen = compact ? drawer === "left" : desktopLeft;
  const rightOpen = compact ? drawer === "right" : desktopRight;
  function toggleLeft(panel: LeftPanel) {
    const show = !leftOpen || leftPanel !== panel;
    setLeftPanel(panel);
    if (compact) setDrawer(show ? "left" : null);
    else setDesktopLeft(show);
  }
  function toggleRight(panel: RightPanel) {
    const show = !rightOpen || rightPanel !== panel;
    setRightPanel(panel);
    if (compact) setDrawer(show ? "right" : null);
    else setDesktopRight(show);
  }
  function closeSidebar(side: "left" | "right") {
    if (compact) { setDrawer(null); return; }
    if (side === "left") setDesktopLeft(false);
    else setDesktopRight(false);
    document.querySelector<HTMLButtonElement>(`.editor-rail-${side} [aria-expanded="true"]`)?.focus();
  }
  useEffect(() => {
    const media = window.matchMedia("(max-width: 1023px)");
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
    if (compact) setDrawer("right");
    else setDesktopRight(true);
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
      setSurfaces(!!visualization.translation_path);
    }
    // Each selection owns its render acknowledgment, even when revisiting the same call.
    const receipt = {...visualization};
    return new Promise<string | undefined>(finish => {
      const waitMs = receipt.material_view ? 120000 : 3000;
      const timer = window.setTimeout(() => finishReview(receipt, "三维场景未能及时确认本步。"), waitMs);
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
  async function startHistory(traceId?: string, fromCall?: number, playGroup = false, firstStep = step) {
    const autoplay = !fromCall || playGroup;
    const token = ++generation.current;
    setPreparing(true);
    setMode("stopped");
    try {
      const items: HistoryItem[] = [];
      if (traceId) {
        for (const call of journal.calls.filter(c => c.trace_id === traceId))
          items.push(operationItem(call, {branch, step}));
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
          if (!fromCall && row.step < firstStep) continue;
          if (row.step) items.push(operationItem(row.commit, {branch, step: row.step}, summaries[row.step - 1]));
          for (const call of [...row.inherited, ...row.calls].filter(c => c.status !== "running")) {
            items.push(operationItem(call, {branch: row.origin, step: row.step}));
          }
        }
      }
      const traceIds = new Set(items.flatMap(item => item.call?.trace_id ? [item.call.trace_id] : []));
      if (traceId) traceIds.add(traceId);
      const notes = traceIds.size ? await readReplayNotes([...traceIds]).catch(() => undefined) : undefined;
      if (token !== generation.current) return;
      const scope = {branch, step: fromCall ? 0 : firstStep, traceIds: [...traceIds], notesComplete: notes?.running === false};
      const timeline = timelineItems(items, notes?.events ?? [], scope, traceId);
      const index = fromCall ? timeline.findIndex(i => i.kind === "operation" && i.call?.id === fromCall) : 0;
      if (!timeline.length || index < 0) {setReviewIssue("当前范围没有已完成的可回放操作。"); return;}
      leaveReview();
      setFinding(undefined); setMotion(undefined);
      setHistoryRun({items: timeline, index, playing: autoplay, replay: token, finished: false,
        followLive: autoplay, liveAvailable: notes?.running ?? false, scope, traceScope: traceId, initialCallId: autoplay ? undefined : fromCall});
      setDrawer(null);
      return token;
    } catch (failure) {
      if (token === generation.current) setReviewIssue(String(failure));
    } finally {if (token === generation.current) setPreparing(false);}
  }
  function runPlaying(playing: boolean) {
    setHistoryRun(r => r && {...r, index: playing && r.finished ? 0 : r.index,
      replay: r.replay + (playing && r.finished ? 1 : 0), finished: false, playing,
      followLive: playing && r.liveAvailable});
  }
  const focusedSweep = !historyRun && surfaces && displayedMotion && displayedMotion.branch === view?.branch &&
    displayedMotion.step === view.step ? displayedMotion : undefined;
  const recordCurrent = !historyRun && !focusedSweep && !!displayedVisualization;
  const recording = video.phase === "recording";
  const videoTitle = focusedSweep ? "从查询起点播放转动并保存视频" : recordCurrent ?
    "录制当前操作和视口，点结束并保存即可下载" : historyRun && !historyRun.finished ?
    "从当前回放位置生成工作台视频" : "快闪播放整个回合并保存工作台视频";
  function recordReplay() {
    if (recording) {video.save(); return;}
    void video.start(fileName, async () => {
      if (focusedSweep) {
        setVideoTarget({kind: "sweep", callId: focusedSweep.id, token: performance.now()});
      } else if (historyRun) {
        setVideoTarget({kind: "history", replay: historyRun.replay + Number(historyRun.finished)});
        runPlaying(true);
      } else if (!recordCurrent) {
        setFlashPlayback(true);
        const replay = await startHistory(latestAgentTrace, undefined, false, 0);
        if (replay === undefined) throw new Error("未能开始回放，请先选择有记录的操作。");
        setVideoTarget({kind: "history", replay});
      }
    });
  }
  const onVideoSweepEnd = useCallback((token: number, issue?: string) => {
    if (videoTarget?.kind !== "sweep" || videoTarget.token !== token) return;
    if (issue) video.fail(issue);
    else video.save();
  }, [videoTarget, video.fail, video.save]);
  useEffect(() => {
    if (video.phase === "idle") setVideoTarget(null);
    if (!recording || !videoTarget) return;
    if (videoTarget.kind === "sweep") {
      if (focusedSweep?.id !== videoTarget.callId) video.save();
    } else if (!historyRun || historyRun.replay !== videoTarget.replay || historyRun.finished) {
      const timer = window.setTimeout(video.save, historyRun?.finished ? 800 : 0);
      return () => window.clearTimeout(timer);
    }
  }, [recording, video.phase, videoTarget, historyRun?.replay, historyRun?.finished, focusedSweep?.id, video.save]);
  const replayScope = historyRun?.scope;
  const followLive = historyRun?.followLive;
  useEffect(() => {
    if (!replayScope) return;
    setHistoryRun(run => run?.scope === replayScope ? updateRunTimeline(run, journal.calls) : run);
  }, [journal.calls, replayScope]);
  useEffect(() => {
    if (!replayScope?.traceIds.length || replayScope.notesComplete) return;
    const scope = replayScope;
    const controller = new AbortController();
    let timer: number | undefined;
    async function refresh() {
      try {
        const {events, running} = await readReplayNotes(scope.traceIds, controller.signal);
        if (controller.signal.aborted) return;
        setHistoryRun(run => {
          if (run?.scope !== scope) return run;
          return {...updateRunTimeline(run, [], events), liveAvailable: running};
        });
        if (!running || !followLive) return;
      } catch {
        if (controller.signal.aborted) return;
      }
      timer = window.setTimeout(refresh, 1500);
    }
    void refresh();
    return () => {controller.abort(); window.clearTimeout(timer);};
  }, [replayScope, followLive]);
  function finishItem(issue?: string, through = historyRun?.index) {
    if (issue) setReviewIssue(issue);
    setHistoryRun(r => {
      if (!r || through === undefined || r.items !== historyRun?.items || r.index !== historyRun.index || !r.playing) return r;
      if (issue) return {...r, playing: false};
      if (through + 1 >= r.items.length) return {...r, playing: false, finished: true};
      return {...r, index: through + 1};
    });
  }
  function showEdit(item: HistoryItem) {
    leaveReview(); setFinding(undefined); setMotion(undefined); seek(item.agentEvent ? 1 : 0);
    setPinned({branch: item.branch, step: item.step, tip: item.branch === state.branch ? state.tip :
      Math.max(item.step, ...historyRun!.items.filter(i => i.branch === item.branch).map(i => i.step))});
    setBrowsedPage(null);
  }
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
  const reviewingEdit = reviewedCall && recordedEdit(reviewedCall)?.step === step && reviewedCall.tool === active?.tool;
  const header = <header className="editor-topbar">
    <a className="editor-library" href="/" aria-label="返回工程列表" title="返回工程列表">
      <span className="brand-mark"><Boxes size={23}/></span>
      <GradientText colors={["#ecf4ff", "#b4beff", "#a7d9ff", "#dddfff"]} speed={18} sweep={false}>AnGrid</GradientText>
    </a>
    <Separator orientation="vertical" className="editor-divider"/>
    <h1 title={fileName}>{fileName}</h1>
    <div className="headline-stats editor-scene-stats" aria-label="场景统计">
      <span><Box size={13}/><b>{entityCount}</b> 个物体</span>
      <span><Scan size={13}/><b>{current.selection.length}</b> 个选中</span>
    </div>
    <div className="editor-header-tools">
      {pinned && <button className="return-head" onClick={followHead}>返回当前步骤</button>}
      <DocumentFiles onName={setFileName}/>
      <label className="branch" title={`当前分支 · ${state.branch}`}><GitBranch size={14}/>
        <select aria-label="切换分支" value={state.branch} disabled={busy || !writable}
          onChange={e => { followHead(); void act("history_switch", { branch: e.target.value }); }}>
          {state.branches.map(branch => <option key={branch} value={branch}>{branch}</option>)}</select></label>
      {compact && <div className="editor-mobile-panels">
        <IconButton icon={<PanelLeft/>} label={leftOpen ? "收起场景工具" : "打开场景工具"} pressed={leftOpen} aria-expanded={leftOpen} aria-controls="editor-left-panel" onClick={() => toggleLeft(leftPanel)}/>
        <IconButton icon={<PanelRight/>} label={rightOpen ? "收起工程侧栏" : "打开工程侧栏"} pressed={rightOpen} aria-expanded={rightOpen} aria-controls="editor-right-panel" onClick={() => toggleRight(rightPanel)}/>
      </div>}
    </div>
  </header>;
  const notices = <>
      {!writable && <p className="lease-status" role="status" aria-label="工程编辑状态">{lease === "in_use"
        ? "只读浏览 · 该工程已在另一个页面中打开。编辑页面关闭后可在此继续编辑。"
        : "只读浏览 · 正在连接工程服务并确认编辑权…"}</p>}
      {(error || readError || motionError || reviewIssue) && <p className="session-error" role="alert">{error || readError || motionError || reviewIssue}</p>}
  </>;
  const leftSidebar = <aside id="editor-left-panel" aria-label="工作台侧栏" className="sidebar history">
        {compact && <PanelRail side="left" options={leftPanelOptions} active={leftPanel} open={leftOpen} onToggle={toggleLeft}/>}
        <div className="editor-side-body">
          <div className="panel-heading left-panel-heading">
            <TextReveal key={leftPanel} as="h2" text={leftPanel === "history" ? "操作历史" : "场景工具"} by="char" stagger={24} duration={260}/>
            {leftPanel === "history" && <span className="panel-step-total"><NumberTicker value={tip} duration={380} locale="zh-CN"/> 步</span>}
            <IconButton icon={<X/>} label="关闭工作台侧栏" onClick={() => closeSidebar("left")}/>
          </div>
          {leftPanel === "history" && <div id="panel-history" role="region" aria-label="历史记录" className="history-main-content">
          <QuestionCoverage brief={taskBrief.record}/>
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
          <RecentCallHistory branch={branch} steps={steps} journal={journal} labels={partLabels}
            selected={historyRun ? presentedItem?.call?.id : undefined}
            editStep={presentedItem?.branch === branch ? presentedItem.edit?.step : undefined}
            follow={!!historyRun?.playing && leftOpen}
            showPreparation={pageStart === 1} onOpenCall={(id, playGroup) => void startHistory(undefined, Number(id), playGroup)}
            onReceipt={openCall} onOpenLog={() => openCall()} renderStep={(s, editDetail) => {
            const { title, icon: Icon } = describe(s);
            return <button className="history-row" aria-current={step === s.step ? "step" : undefined} onClick={() => choose(s.step)}>
              <span className="step-marker" title={`世界状态步骤 ${s.step}`}>{String(s.step).padStart(2, "0")}</span>
              <span className="row-body"><strong>{toolTitle(tools, s.tool, title)}</strong>
                {editDetail && <small>{editDetail}</small>}
                {s.source_message && <small className="history-edit-intent">{s.source_message}</small>}
                <small>{detail(s)}</small>
                {!viewingOtherBranch && s.step === state.head && <Badge tone="info" dot className="head-marker">执行位置</Badge>}
                {!viewingOtherBranch && s.step > state.head && <small>已撤销</small>}</span><Icon size={16}/></button>;
          }}/>
          </div>}
          <div id="panel-tools" role="region" aria-label="工具调用" className="tools-main-content" hidden={leftPanel !== "tools"}>
            <div ref={setControlsHost}/>
            <SidebarSection title="世界参数" icon={<Cuboid size={16}/>} defaultOpen={false}>
              <dl className="world-facts">
                <div><dt>世界版本</dt><dd>v{current.version}</dd></div>
                <div><dt>格宽</dt><dd>{view.cellSize} m</dd></div>
                <div><dt>向上轴</dt><dd>+Z</dd></div>
                <div><dt>分支</dt><dd>{view.branch}</dd></div>
                <div><dt>当前视图</dt><dd>第 {step} / {tip} 步</dd></div>
                <div><dt>执行位置</dt><dd>{state.branch} · 第 {state.head} 步</dd></div>
                <div><dt>场景实体</dt><dd>{entityCount}</dd></div>
                <div><dt>选中实体</dt><dd>{current.selection.length}</dd></div>
              </dl>
            </SidebarSection>
            {leftPanel === "tools" && <>
            {!pinned && <GeometryControls frame={current} busy={!canEdit} act={act} importModel={importModel}/>}
          {mode === "stopped" && <div hidden={!ready}><GeometryTools frame={current} snapshot={snapshot} branch={view.branch}
            step={step} canEdit={atEditableStep && ready} busy={busy || !ready} act={act} addModel={addModel}
            focusRegion={canFocus ? focusRegion : undefined}/></div>}
          {ready && mode === "stopped" && progress === 1 && <QueryPrecision sessionId={state.session_id}
            branch={view.branch} step={step}
            cellSize={view.cellSize} frame={current}/>}
          <CatalogConsole snapshot={snapshot} branch={view.branch} step={step} canEdit={canEdit} writeTool={writeTool} frame={current}/>
            </>}
          </div>
          <div className="sidebar-playback" role="group" aria-label="历史回放">
            <div className="playback-glow" aria-hidden="true"><GradientFloor colors={["#73a9ff", "#6863dc", "#475fac"]} speed={0}/></div>
            {pinned && <button className="return-head" onClick={followHead}>{writable ? "返回执行位置进行编辑" : "返回执行位置"}</button>}
            {!historyRun && latestAgentTrace && <Button icon={<ListVideo size={17}/>} size="lg"
              disabled={!journal.loaded || preparing || !ready} onClick={() => openTrace(latestAgentTrace)}>
              回放最近一轮 AI 操作
            </Button>}
            <Button icon={historyRun?.playing ? <Pause size={16}/> : <ListVideo size={17}/>} size="lg"
              variant={!historyRun && latestAgentTrace ? "secondary" : "primary"}
              disabled={!journal.loaded || preparing || !ready} onClick={() => historyRun ?
                runPlaying(!historyRun.playing) : void startHistory()}>
              {preparing ? "正在读取操作…" : historyRun ? historyRun.playing ? "暂停连续播放" : historyRun.finished ? "重新播放过程" : "继续过程回放" : "从当前步骤开始回放"}
            </Button>
          </div>
        </div>
        </aside>;
  const historyItem = historyRun && presentedItem;
  const linkedParams = new URLSearchParams(location.search);
  const graphCallId = historyItem?.call?.id ?? reviewedCall?.id ??
    (Number(linkedParams.get("call") || linkedParams.get("rotation_call")) || undefined);
  const graphTrace = historyItem?.call?.trace_id ?? historyItem?.agentEvent?.trace_id ?? historyRun?.traceScope ??
    (graphCallId ? journal.calls.find(call => call.id === graphCallId)?.trace_id : undefined) ??
    linkedParams.get("trace_id") ?? latestAgentTrace ?? latestRecordedTrace;
  const canvas = <section className="center" aria-label="场景与回放">
          <div className="editor-scene-bar">
            <div className="editor-scene-controls">
              <h2><Box size={15}/>{displayedVisualization?.asset_geometry ? "资产局部视图" : "三维场景"}</h2>
              {!displayedVisualization?.asset_geometry && <><button type="button" className="view-mode" aria-pressed={surfaces} disabled={mode !== "stopped"}
                onClick={() => setViewChoice(surfaces ? "cells" : modelHasSource ? "auto" : "source")}>{surfaces ? "查看立方格" : "查看源曲面"}</button>
              <ViewCapture sessionId={state.session_id} branch={view.branch} step={step} entities={current.entities ?? []}/></>}
              <TaskLogicGraph calls={journal.calls} trace={graphTrace} activeId={graphCallId} onReceipt={openCall}/>
              <button type="button" className="view-mode replay-video-button" data-recording={recording}
                disabled={video.phase === "choosing" || video.phase === "saving" ||
                  (!recording && (!journal.loaded || preparing || !ready || (!tip && !journal.calls.length && !historyRun)))}
                title={videoTitle} onClick={recordReplay}>{recording ? <Square size={13}/> : <Video size={15}/>}
                {recording ? "结束并保存" : video.phase === "choosing" ? "请选择当前标签页" :
                  video.phase === "saving" ? "正在保存…" : "生成视频"}</button>
            </div>
            {video.message && <small className="video-export-status" role="status">{video.message}</small>}
          </div>
          {displayedVisualization?.asset_geometry ? <AssetObservationViewport asset={displayedVisualization.asset_geometry}
            calls={journal.calls} callId={reviewedCallId} receipt={displayedVisualization} cellSize={view.cellSize} onReviewReady={finishReview}/>
          : displayedVisualization?.material_view && !surfaces && !displayedVisualization.traversal_event ? <MaterialViewport
            view={displayedVisualization.material_view} receipt={displayedVisualization} cubes={current.cubes}
            cellSize={view.cellSize} onReady={finishReview}/>
          : surfaces ? <SurfaceViewport key={state.session_id + "/" + view.branch}
            visualization={displayedVisualization} onReviewReady={finishReview}
            sequencePlaying={historyRun?.playing} flash={!!historyRun && flashPlayback}
            videoSweep={recording && videoTarget?.kind === "sweep" ? videoTarget : undefined}
            onVideoSweepEnd={onVideoSweepEnd}
            onSequencePlaying={historyRun ? runPlaying : undefined} onPathEndDrawn={setPathEndDrawn}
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
          {historyRun ? <HistoryPlayback key={historyRun.replay} run={historyRun} onPresent={setPresentedItem} labels={partLabels} step={step} tip={tip} animated={!!active?.animated} ready={ready &&
            view.branch === historyRun.items[historyRun.index].branch && view.step === historyRun.items[historyRun.index].step}
            pathPresented={!surfaces || !!reviewIssue || (!!displayedVisualization && pathEndDrawn === displayedVisualization)}
            flashPlayback={flashPlayback} onFlash={setFlashPlayback} onEdit={showEdit} onProgress={seek} show={reviewCallVisualization} onPlaying={runPlaying}
            onReceipt={openCall} onIndex={(index, playing) => setHistoryRun(r => r && {...r, index, finished: false,
              playing: playing ?? r.playing, followLive: playing === undefined ? r.followLive : playing && r.liveAvailable})}
            onFinish={finishItem} onClose={followHead}/> : activeVisualization?.review_tool && !reviewingEdit ? (
          <div className="player player-collapsed" aria-label="当前调用">
            <div className="player-header">
              <strong><ListVideo size={16}/>{operationTitle(tools, activeVisualization.review_tool, reviewedCall?.title)}</strong>
              <div className="player-header-actions">
                <span className="player-status">调用 #{activeVisualization.review_call_id}</span>
                <span className="step-count">步骤 {step} / {tip}</span>
              </div>
            </div>
          </div>) :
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
                style={{background: `linear-gradient(to right, var(--green) ${progress*100}%, var(--editor-raised) ${progress*100}%)`}}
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
        </section>;
  const rightSidebar = <aside id="editor-right-panel" aria-label="工程 AI 与调用记录" className="sidebar calls">
        {compact && <PanelRail side="right" options={rightPanelOptions} active={rightPanel} open={rightOpen} onToggle={toggleRight}/>}
        <div className="editor-side-body">
          <div className="panel-heading right-panel-heading">
            <TextReveal key={rightPanel} as="h2" text={rightPanel === "ai" ? "工程 AI" : "调用记录"} by="char" stagger={24} duration={260}/>
            <IconButton icon={<X/>} label="关闭侧栏" onClick={() => closeSidebar("right")}/>
          </div>
          <div id="panel-ai" role="region" aria-label="工程 AI" className="ai-panel" hidden={rightPanel !== "ai"}>
            <AgentChat enabled={rightOpen && rightPanel === "ai"} taskBrief={taskBrief} onOpenTrace={openTrace} onLabels={setPartLabels}/>
          </div>
          <div id="panel-calls" role="region" aria-label="调用记录" className="call-content" hidden={rightPanel !== "calls"}>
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
            <ExecutionLog key={traceView} journal={journal.calls} visible={rightOpen && rightPanel === "calls"} onPosition={viewExecutionPosition}
              onPlayTrace={journal.loaded ? traceId => void startHistory(traceId) : undefined}
              externalPlayback={!!historyRun} onLinkedSnapshot={setPinned}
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
        </div>
        </aside>;
  return <ViewportControlsHost.Provider value={controlsHost}>
    <EditorShellFlat header={header} notices={notices} compact={compact} leftOpen={leftOpen} rightOpen={rightOpen}
      onDismiss={() => setDrawer(null)} leftPanel={leftSidebar} rightPanel={rightSidebar}
      leftRail={!compact && <PanelRail side="left" options={leftPanelOptions} active={leftPanel} open={leftOpen} onToggle={toggleLeft}/>}
      rightRail={!compact && <PanelRail side="right" options={rightPanelOptions} active={rightPanel} open={rightOpen} onToggle={toggleRight}/>}>
      {canvas}
    </EditorShellFlat>
  </ViewportControlsHost.Provider>;
}

function App() {
  const lease = useEditorLease();
  const { snapshot, connectionError, actionError, busy, act, writeTool, importModel, addModel, focusRegion, regionDraft } =
    useSession(lease === "ready");
  if (invalidProjectPath) {
    return <main className="log-observer"><h1>AnGrid 几何工作台</h1><p role="alert">工程地址无效，请检查工程 ID。</p><a href="/">返回工程列表</a></main>;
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

createRoot(document.getElementById("root")!).render(isLibraryPage ? <DocumentFiles home/> : <ToolCatalogProvider><AgentSessionProvider><App/></AgentSessionProvider></ToolCatalogProvider>);
