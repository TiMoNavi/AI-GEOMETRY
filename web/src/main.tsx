import { useEffect, useId, useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { ArrowUpFromLine, Axis3d, Box, Boxes, Check, ChevronLeft, ChevronRight,
  Code2, Cuboid, GitBranch, History, Layers3, ListVideo, MessageSquare,
  Pause, Play, Redo2, RotateCcw, Scan, Undo2, UserRound, X } from "lucide-react";
import RegionViewport from "./RegionFocus";
import SurfaceViewport, { readRotationCall, useLatestRotation, type RotationCall } from "./SurfaceViewport";
import CatalogConsole, { type WriteTool } from "./CatalogConsole";
import DocumentFiles from "./DocumentFiles";
import { documentId, invalidProjectPath, isLibraryPage } from "./documents";
import { useEditorLease, type EditorLeaseStatus } from "./editorLease";
import ViewCapture from "./ViewCapture";
import QueryPrecision from "./QueryPrecision";
import GeometryTools from "./GeometryTools";
import ExecutionLog, { type ExecutionPosition } from "./ExecutionLog";
import ProjectFindings, { surfaceRegions, type Finding } from "./ProjectFindings";
import { previewStep, type Frame } from "./replay";
import { pageSize, useHistoryView, useSession, type RegionRequest, type Summary, type ToolAction, type Snapshot } from "./session";
import { ToolCatalogProvider, toolTitle, useToolCatalog } from "./toolCatalog";
import "./style.css";

const durationMs = 2000;
const descriptions = {
  generate_stack: { title: "生成方块堆", icon: Boxes },
  instantiate_geometry_asset: { title: "实例化几何资产", icon: Box },
  "geometry-edit-plate-hole": { title: "编辑平板通孔", icon: Cuboid },
  "geometry-edit-parametric-parts": { title: "联动部件尺寸与轮廓", icon: Cuboid },
  "geometry-create-assembly": { title: "创建装配", icon: Boxes },
  "geometry-reparent-entity": { title: "更改父部件", icon: GitBranch },
  "geometry-extract-part": { title: "提取为独立实体", icon: Boxes },
  "geometry-split-part": { title: "用平面拆分部件", icon: Cuboid },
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
  if (s.status === "failed") return s.error;
  return `${s.hit_count} 个实体`;
}
type Playback = "stopped" | "single" | "sequence";
type Drawer = "history" | "calls" | null;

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
  const tip = viewingOtherBranch && pinned ? pinned.tip : state.tip;
  const requestedStep = pinned?.step ?? state.head;
  const pageOf = (index: number) => Math.floor((Math.max(1, index) - 1) / pageSize) * pageSize + 1;
  const pageStart = browsedPage?.branch === branch ? Math.min(browsedPage.start, pageOf(tip)) : pageOf(requestedStep);
  const { view, steps, ready, error: readError } = useHistoryView(state.session_id, branch, requestedStep, tip, pageStart);
  const step = view?.step ?? requestedStep;
  const [progress, setProgress] = useState(1);
  const [mode, setMode] = useState<Playback>("stopped");
  const [playbackRun, setPlaybackRun] = useState(0);
  const [drawer, setDrawer] = useState<Drawer>(() => new URLSearchParams(location.search).has("call") ? "calls" : null);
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
    const url = new URL(location.href);
    for (const key of ["rotation_call", "call", "finding"]) url.searchParams.delete(key);
    history.replaceState(history.state, "", url);
    setFinding(undefined);
    setMotion(undefined);
    setMode("stopped");
    setPinned(null);
    setBrowsedPage(null);
    seek(1);
    setDrawer(null);
  }
  function choose(targetStep: number) {
    setFinding(undefined);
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
    setFinding(undefined);
    setMotion(undefined);
    if (position.branch === state.branch && position.head === state.head) {
      followHead();
      return;
    }
    setMode("stopped");
    setPinned({ branch: position.branch, step: position.head, tip: position.tip });
    setBrowsedPage(null);
    seek(1);
    setDrawer(null);
  }
  function play(mode: "single" | "sequence", restart = false) {
    setFinding(undefined);
    setMotion(undefined);
    if (restart || progressRef.current >= 1) seek(0);
    setPinned({ step, branch, tip });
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
      else if (mode === "sequence" && step < tip) {
        seek(0);
        setBrowsedPage(null);
        setPinned({ step: step + 1, branch, tip });
      } else setMode("stopped");
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [step, active?.animated, branch, tip, ready, mode, playbackRun]);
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
      {(error || readError || motionError) && <p className="session-error" role="alert">{error || readError || motionError}</p>}
      <div className="workbench">
        {drawer && <button className="scrim" aria-label="关闭面板" onClick={() => setDrawer(null)}/>}
        <aside aria-label="操作历史" className={`sidebar history ${drawer === "history" ? "open" : ""}`}>
          <div className="panel-heading"><History size={18}/><h2>操作历史</h2><span className="count">{tip}</span>
            <button className="close" aria-label="关闭操作历史" onClick={() => setDrawer(null)}><X/></button></div>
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
          <ol className="history-list">{steps.map(s => {
            const { title, icon: Icon } = describe(s);
            return <li key={s.step}><button className="history-row" aria-current={step === s.step ? "step" : undefined} onClick={() => choose(s.step)}>
              <span className="step-marker">{String(s.step).padStart(2, "0")}</span>
              <span className="row-body"><strong>{toolTitle(tools, s.tool, title)}</strong><small>{s.status === "failed" && "失败 · "}{detail(s)}</small>
                {!viewingOtherBranch && s.step === state.head && <small className="head-marker">执行位置</small>}
                {!viewingOtherBranch && s.step > state.head && <small>已撤销</small>}</span><Icon size={16}/></button></li>;
          })}</ol>
          <button className="sequence" disabled={!tip || !ready} onClick={() => mode === "sequence" ? setMode("stopped") : play("sequence", true)}>
            {mode === "sequence" ? <Pause size={16}/> : <ListVideo size={17}/>}
            {mode === "sequence" ? "暂停连续播放" : "从此步连续播放"}</button>
          {pinned ? <button className="sequence" onClick={followHead}>{writable ? "返回执行位置进行编辑" : "返回执行位置"}</button>
            : <GeometryControls frame={current} busy={!canEdit} act={act} importModel={importModel}/>}
          {mode === "stopped" && <div hidden={!ready}><GeometryTools frame={current} snapshot={snapshot} branch={view.branch}
            step={step} canEdit={atEditableStep && ready} busy={busy || !ready} act={act} addModel={addModel}
            focusRegion={canFocus ? focusRegion : undefined}/></div>}
          {ready && mode === "stopped" && progress === 1 && <QueryPrecision sessionId={state.session_id}
            branch={view.branch} step={step}
            cellSize={view.cellSize} frame={current}/>}
          <CatalogConsole snapshot={snapshot} branch={view.branch} step={step} canEdit={canEdit} writeTool={writeTool}/>
          <div className="world-meta"><h3><Cuboid size={15}/>世界参数</h3><dl>
            <div><dt>世界版本</dt><dd>v{current.version}</dd></div>
            <div><dt>格宽</dt><dd>{view.cellSize} m</dd></div>
            <div><dt>向上轴</dt><dd>+Z</dd></div></dl></div>
        </aside>
        <section className="center" aria-label="场景与回放">
          <div className="viewport-head"><h2><Box size={17}/>三维场景</h2>
            <button type="button" className="view-mode" aria-pressed={surfaces} disabled={mode !== "stopped"}
              onClick={() => setViewChoice(surfaces ? "cells" : modelHasSource ? "auto" : "source")}>{surfaces ? "查看立方格" : "查看源曲面"}</button>
            <ViewCapture sessionId={state.session_id} branch={view.branch} step={step}/>
            {!surfaces && <div className="legend"><span><i/>实体</span><span><i/>选区</span></div>}
            <div className="mobile-nav"><button aria-label="打开操作历史" onClick={() => setDrawer("history")}><History size={17}/></button>
              <button aria-label="打开调用记录" onClick={() => setDrawer("calls")}><MessageSquare size={17}/></button></div>
          </div>
          {surfaces ? <SurfaceViewport key={state.session_id + "/" + view.branch}
            sessionId={state.session_id} branch={view.branch} step={view.step} cellSize={view.cellSize}
            cubes={current.cubes} preview={!displayedMotion && progress < 1 ? preview.cubes : undefined}
            focus={ready && progress === 1 && state.region_focus?.branch === view.branch &&
              state.region_focus.step === view.step && state.region_focus.world_version === current.version ? state.region_focus : null}
            onPick={canFocus && !busy ? id => { void focusRegion({branch: view.branch, step: view.step, address: id ? {entity_id: id} : null}); } : undefined}
            onSelect={canEdit ? id => void act("select_ids", { ids: [id] }, "点选并选中整个物体") : undefined}
            motion={displayedMotion?.branch === view.branch && displayedMotion.step === view.step ? displayedMotion : undefined}
            regions={finding?.branch === view.branch && finding.step === view.step ? findingRegions : undefined}
            empty={!current.cubes.length}/>
          : <RegionViewport cubes={cubes} ghosts={ghosts} cellSize={view.cellSize} version={current.version} frame={current} act={act}
            mixedSurface={viewChoice === "mixed"} onMixedSurfaceChange={value => setViewChoice(value ? "mixed" : "cells")}
            branch={view.branch} step={view.step} shared={state.region_focus} draft={regionDraft}
            showSnapshot={ready && mode === "stopped" && progress === 1}
            canFocus={canFocus && (!busy || !!regionDraft)}
            canEdit={canEdit} publish={focusRegion}
            selectEntity={id => void act("select_ids", { ids: [id] }, "点选并选中整个物体")}/>}
          <div className="player"><div className="player-header"><strong><ActiveIcon size={16}/>{active ? toolTitle(tools, active.tool, activeTitle) : activeTitle}</strong>
            <span className="player-status">{viewingOtherBranch && `浏览分支 ${branch} · `}{active?.animated ? `${Math.round(progress * 100)}%` : active ? "瞬时结果" : ""}</span></div>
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
                setPlaybackRun(v => v + 1); setMode("single");
              }}><RotateCcw size={15}/></button>}
              <small>{active?.animated ? `${(2 * progress).toFixed(1)} / 2.0 s` : "查看结果"}</small>
              <span className="step-count">步骤 {step} / {tip}</span>
            </div>
          </div>
        </section>
        <aside aria-label="调用记录" className={`sidebar calls ${drawer === "calls" ? "open" : ""}`}>
          <div className="panel-heading"><MessageSquare size={17}/><h2>调用记录</h2>
            <button className="close" aria-label="关闭调用记录" onClick={() => setDrawer(null)}><X/></button></div>
          <div className="call-content">
            <ProjectFindings sessionId={state.session_id} revision={state.revision} open={item => {
              setFinding(item); setMotion(undefined); setSurfaces(true); setMode("stopped"); seek(1);
              setPinned({branch: item.branch, step: item.step, tip: item.branch === state.branch ? state.tip : item.step});
              setBrowsedPage(null); setDrawer(null);
              const url = new URL(location.href);
              url.searchParams.set("finding", item.id);
              url.searchParams.set("finding_branch", item.branch);
              url.searchParams.set("finding_step", String(item.step));
              url.searchParams.delete("call"); url.searchParams.delete("rotation_call");
              history.replaceState(history.state, "", url);
            }}/>
            <ExecutionLog visible={!compact || drawer === "calls"} onPosition={viewExecutionPosition}
              onLinkedSnapshot={setPinned}/>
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
