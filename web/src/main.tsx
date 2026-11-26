import { useEffect, useId, useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { ArrowUpFromLine, Axis3d, Box, Boxes, Check, ChevronLeft, ChevronRight,
  Code2, Cuboid, GitBranch, History, Layers3, ListVideo, MessageSquare,
  Pause, Play, Redo2, RotateCcw, Scan, Undo2, UserRound, X } from "lucide-react";
import RegionViewport from "./RegionFocus";
import DocumentFiles from "./DocumentFiles";
import { documentId } from "./documents";
import ViewCapture from "./ViewCapture";
import QueryPrecision from "./QueryPrecision";
import { previewStep, type Frame } from "./replay";
import { pageSize, useHistoryView, useSession, type RegionRequest, type Summary, type ToolAction, type Snapshot } from "./session";
import "./style.css";

const durationMs = 2000;
const descriptions = {
  generate_stack: { title: "生成方块堆", icon: Boxes },
  instantiate_geometry_asset: { title: "导入模型到场景", icon: Box },
  select_top: { title: "选中顶层", icon: Scan },
  select_ids: { title: "按 ID 选中", icon: Scan },
  translate: { title: "移动方块", icon: ArrowUpFromLine },
};
function describe(s: { tool: string }) {
  return descriptions[s.tool as keyof typeof descriptions] ?? { title: s.tool, icon: Code2 };
}
function detail(s: Summary) {
  if (s.status === "failed") return s.error;
  return s.tool === "translate" || s.tool === "generate_stack" ? `${s.hit_count} 个方块` : `${s.hit_count} 个方块选中`;
}
type Playback = "stopped" | "single" | "sequence";
type Drawer = "history" | "calls" | null;

interface WorkbenchProps {
  snapshot: Snapshot;
  busy: boolean;
  act: (tool: ToolAction, args?: Record<string, unknown>, sourceMessage?: string) => Promise<void>;
  importModel: (sourcePath: string, voxelSize: number, partIds: string[], entityId: string) => Promise<void>;
  focusRegion: (request: RegionRequest) => Promise<void>;
  regionDraft: RegionRequest | null;
  error: string;
}

function GeometryControls({ frame, busy, act, importModel }: Pick<WorkbenchProps, "busy" | "act" | "importModel"> & { frame: Frame }) {
  const [offsets, setOffsets] = useState(["0", "0", "0"]);
  const [sourcePath, setSourcePath] = useState("competition/AI-Geometry-Models/GLTF/AI_Geometry_Input.glb");
  const [parts, setParts] = useState("A002");
  const [voxelSize, setVoxelSize] = useState("0.2");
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

function Workbench({ snapshot, busy, act, importModel, focusRegion, regionDraft, error }: WorkbenchProps) {
  const { state } = snapshot;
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
  const [drawer, setDrawer] = useState<Drawer>(null);
  const progressRef = useRef(1);
  const requestId = useId();
  const active = view?.entry;
  const preview = useMemo(() => view && previewStep(view.frame, view.entry, view.cellSize, progress), [view, progress]);

  function seek(fraction: number) {
    progressRef.current = fraction;
    setProgress(fraction);
  }
  function followHead() {
    setMode("stopped");
    setPinned(null);
    setBrowsedPage(null);
    seek(1);
    setDrawer(null);
  }
  function choose(targetStep: number) {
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
  function play(mode: "single" | "sequence", restart = false) {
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

  if (!view || !preview) return <main><h1>AnGrid 几何工作台</h1><p role="status">{readError || "正在读取步骤…"}</p></main>;
  const current = view.frame;
  const { cubes, ghosts } = preview;
  const canEdit = !busy && ready && !pinned && mode === "stopped" && progress === 1
    && view.branch === state.branch && view.step === state.head;
  const entityCount = new Set(cubes.map(cube => cube.entityId ?? cube.id)).size;
  const { title: activeTitle, icon: ActiveIcon } = active ? describe(active) : { title: "初始状态", icon: Cuboid };
  return <div className="app">
    <header className="topbar">
      <div className="brand"><span className="brand-mark"><Boxes size={24}/></span><strong>AnGrid</strong></div>
      <span className="top-divider"/><span className="workspace-name">几何工作台</span>
      <DocumentFiles onName={setFileName}/>
      <div className="top-end"><span className="local-status"><i/>本地会话</span>
        <label className="branch"><GitBranch size={14}/>
          <select aria-label="切换分支" value={state.branch} disabled={busy}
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
      {(error || readError) && <p className="session-error" role="alert">{error || readError}</p>}
      <div className="workbench">
        {drawer && <button className="scrim" aria-label="关闭面板" onClick={() => setDrawer(null)}/>}
        <aside aria-label="操作历史" className={`sidebar history ${drawer === "history" ? "open" : ""}`}>
          <div className="panel-heading"><History size={18}/><h2>操作历史</h2><span className="count">{tip}</span>
            <button className="close" aria-label="关闭操作历史" onClick={() => setDrawer(null)}><X/></button></div>
          <div className="history-actions" role="group" aria-label="更改执行位置">
            <button disabled={busy || !state.can_undo} onClick={() => moveHead("history_undo")}><Undo2 size={15}/>撤销</button>
            <button disabled={busy || !state.can_redo} onClick={() => moveHead("history_redo")}><Redo2 size={15}/>重做</button>
          </div>
          {tip > pageSize && <nav className="history-actions" aria-label="历史分页">
            <button disabled={pageStart <= 1} onClick={() => setBrowsedPage({ branch, start: pageStart - pageSize })}>较早一页</button>
            <button disabled={pageStart + pageSize > tip} onClick={() => setBrowsedPage({ branch, start: pageStart + pageSize })}>较晚一页</button>
          </nav>}
          <ol className="history-list">{steps.map(s => {
            const { title, icon: Icon } = describe(s);
            return <li key={s.step}><button className="history-row" aria-current={step === s.step ? "step" : undefined} onClick={() => choose(s.step)}>
              <span className="step-marker">{String(s.step).padStart(2, "0")}</span>
              <span className="row-body"><strong>{title}</strong><small>{s.status === "failed" && "失败 · "}{detail(s)}</small>
                {!viewingOtherBranch && s.step === state.head && <small className="head-marker">执行位置</small>}
                {!viewingOtherBranch && s.step > state.head && <small>已撤销</small>}</span><Icon size={16}/></button></li>;
          })}</ol>
          <button className="sequence" disabled={!tip || !ready} onClick={() => mode === "sequence" ? setMode("stopped") : play("sequence", true)}>
            {mode === "sequence" ? <Pause size={16}/> : <ListVideo size={17}/>}
            {mode === "sequence" ? "暂停连续播放" : "从此步连续播放"}</button>
          {pinned ? <button className="sequence" onClick={followHead}>返回执行位置进行编辑</button>
            : <GeometryControls frame={current} busy={!canEdit} act={act} importModel={importModel}/>}
          {ready && mode === "stopped" && progress === 1 && <QueryPrecision sessionId={state.session_id}
            branch={view.branch} step={step}
            cellSize={view.cellSize} frame={current}/>}
          <div className="world-meta"><h3><Cuboid size={15}/>世界参数</h3><dl>
            <div><dt>世界版本</dt><dd>v{current.version}</dd></div>
            <div><dt>格宽</dt><dd>{view.cellSize} m</dd></div>
            <div><dt>向上轴</dt><dd>+Z</dd></div></dl></div>
        </aside>
        <section className="center" aria-label="场景与回放">
          <div className="viewport-head"><h2><Box size={17}/>三维场景</h2>
            <ViewCapture sessionId={state.session_id} branch={view.branch} step={step}/>
            <div className="legend"><span><i/>实体</span><span><i/>选区</span></div>
            <div className="mobile-nav"><button aria-label="打开操作历史" onClick={() => setDrawer("history")}><History size={17}/></button>
              <button aria-label="打开调用记录" onClick={() => setDrawer("calls")}><MessageSquare size={17}/></button></div>
          </div>
          <RegionViewport cubes={cubes} ghosts={ghosts} cellSize={view.cellSize} version={current.version}
            branch={view.branch} step={view.step} shared={state.region_focus} draft={regionDraft}
            showSnapshot={ready && mode === "stopped" && progress === 1}
            canFocus={state.region_focus !== undefined && ready && mode === "stopped" && progress === 1 && (!busy || !!regionDraft)}
            canEdit={canEdit} publish={focusRegion}
            selectEntity={id => void act("select_ids", { ids: [id] }, "点选并选中整个物体")}/>
          <div className="player"><div className="player-header"><strong><ActiveIcon size={16}/>{activeTitle}</strong>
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
          {active ? <div className="call-content"><h3><UserRound size={14}/>来源指令</h3>
            <blockquote>{active.source_message}</blockquote>
            <h3><Code2 size={15}/>{tip > pageSize ? "本页同指令调用" : "工具调用"}</h3>
            <div className="tool-list">{steps.filter(s => s.source_message === active.source_message).map(s =>
              <button key={s.step} aria-current={s.step === active.step ? "step" : undefined} onClick={() => choose(s.step)}>
                {s.status === "failed" ? <X size={13}/> : <Check size={13}/>}<code>{s.tool}</code><ChevronRight size={13}/></button>)}</div>
            <h3><Layers3 size={15}/>调用详情</h3><dl className="details">
              <div><dt>执行状态</dt><dd>{active.status === "ok" ? "成功" : "失败"}</dd></div>
              <div><dt>命中实体</dt><dd>{active.hit_ids.length}</dd></div>
              <div><dt>版本变化</dt><dd>v{active.version_before} → v{active.version_after}</dd></div></dl>
            {active.error && <p>{active.error}</p>}
            <details key={active.step} className="arguments"><summary aria-controls={requestId}>查看实参</summary>
              <pre id={requestId}>{JSON.stringify(active.args, null, 2)}</pre></details>
          </div> : <div className="call-content">初始状态没有工具调用。</div>}
        </aside>
      </div>
      <footer><span><Axis3d size={15}/>世界坐标系 · 米</span></footer>
    </main>
  </div>;
}

function App() {
  const { snapshot, connectionError, actionError, busy, act, importModel, focusRegion, regionDraft } = useSession();
  if (!snapshot) return <main><h1>AnGrid 几何工作台</h1><DocumentFiles/>
    <p role="status">{connectionError ? `正在重连本地会话 · ${connectionError}` : "正在读取本地会话…"}</p></main>;
  return <Workbench key={snapshot.state.session_id} snapshot={snapshot} busy={busy || !!connectionError} act={act}
    importModel={importModel} focusRegion={focusRegion} regionDraft={regionDraft}
    error={connectionError ? `会话连接中断 · ${connectionError}` : actionError}/>;
}

createRoot(document.getElementById("root")!).render(<App/>);
