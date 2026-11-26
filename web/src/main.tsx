import { useEffect, useId, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { ArrowUpFromLine, Axis3d, Box, Boxes, Check, ChevronLeft, ChevronRight,
  Code2, Cuboid, GitBranch, History, Layers3, ListVideo, MessageSquare,
  MousePointer2, Pause, Play, Redo2, RotateCcw, Scan, Undo2, UserRound, X } from "lucide-react";
import Scene from "./Scene";
import { previewFrame, type Frame, type ReplayStep } from "./replay";
import { useSession, type ToolAction, type Snapshot } from "./session";
import "./style.css";

const durationMs = 2000;
const descriptions = {
  generate_stack: { title: "生成方块堆", icon: Boxes },
  select_top: { title: "选中顶层", icon: Scan },
  select_ids: { title: "按 ID 选中", icon: Scan },
  translate: { title: "移动方块", icon: ArrowUpFromLine },
};
function describe(s: ReplayStep, previous?: ReplayStep) {
  if (s.tool === "translate" && previous?.tool === "select_top" && previous.status === "ok" &&
      s.hit_ids.length === previous.hit_ids.length && s.hit_ids.every((id, i) => id === previous.hit_ids[i])) {
    return { title: "移动顶层", icon: ArrowUpFromLine };
  }
  return descriptions[s.tool as keyof typeof descriptions] ?? { title: s.tool, icon: Code2 };
}
function detail(s: ReplayStep) {
  if (s.status === "failed") return s.error;
  if (s.tool === "generate_stack") return `${s.hit_ids.length} 个方块`;
  if (s.tool === "translate" && Array.isArray(s.args.delta)) return `${s.hit_ids.length} 个方块 · (${s.args.delta.join(", ")}) m`;
  return `${s.hit_ids.length} 个方块选中`;
}
type Playback = "stopped" | "single" | "sequence";
type Drawer = "history" | "calls" | null;

interface WorkbenchProps {
  snapshot: Snapshot;
  busy: boolean;
  act: (tool: ToolAction, args?: Record<string, unknown>, sourceMessage?: string) => Promise<void>;
  error: string;
}

function GeometryControls({ frame, busy, act }: Pick<WorkbenchProps, "busy" | "act"> & { frame: Frame }) {
  const [offsets, setOffsets] = useState(["0", "0", "0"]);
  const delta = offsets.map(Number);
  const validMove = offsets.every(value => value.trim() !== "") && delta.every(Number.isFinite)
    && delta.some(value => value !== 0) && frame.selection.length > 0;
  return <section className="geometry-controls" aria-label="几何编辑">
    <h3><Box size={15}/>几何编辑</h3>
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

function Workbench({ snapshot, busy, act, error }: WorkbenchProps) {
  const { state } = snapshot;
  const [pinned, setPinned] = useState<{ step: number; snapshot: Snapshot } | null>(null);
  // A remote edit can fork or switch branches while a user inspects an old result.
  const viewingOtherBranch = !!pinned && pinned.snapshot.state.branch !== state.branch;
  const viewed = viewingOtherBranch ? pinned.snapshot : snapshot;
  const { timeline } = viewed;
  const steps = timeline.steps;
  const step = Math.min(pinned?.step ?? state.head, steps.length);
  const [progress, setProgress] = useState(1);
  const [mode, setMode] = useState<Playback>("stopped");
  const [playbackRun, setPlaybackRun] = useState(0);
  const [drawer, setDrawer] = useState<Drawer>(null);
  const [inspected, setInspected] = useState<string | null>(null);
  const progressRef = useRef(1);
  const requestId = useId();
  const active = step > 0 ? steps[step - 1] : undefined;
  const current = timeline.frames[step];
  const { cubes, ghosts } = previewFrame(timeline, step, progress);
  const picked = cubes.find(c => c.id === inspected);

  function seek(fraction: number) {
    progressRef.current = fraction;
    setProgress(fraction);
  }
  function followHead() {
    setMode("stopped");
    setPinned(null);
    seek(1);
    setDrawer(null);
  }
  function choose(targetStep: number) {
    if (!viewingOtherBranch && targetStep === state.head) {
      followHead();
      return;
    }
    setMode("stopped");
    setPinned({ step: targetStep, snapshot: viewed });
    seek(1);
    setDrawer(null);
  }
  function moveHead(action: "history_undo" | "history_redo") {
    followHead();
    void act(action);
  }
  function play(mode: "single" | "sequence", restart = false) {
    if (restart || progressRef.current >= 1) seek(0);
    setPinned({ step, snapshot: viewed });
    setMode(mode);
    setDrawer(null);
  }
  useEffect(() => {
    if (mode === "stopped") return;
    let frame = 0;
    const startProgress = progressRef.current;
    const startTime = performance.now();
    // Instant calls show their result immediately. In sequence mode dwell briefly for reading.
    const duration = active?.animated ? durationMs : 650;
    const tick = (now: number) => {
      const fraction = Math.min(1, startProgress + (now - startTime) / duration);
      seek(fraction);
      if (fraction < 1) frame = requestAnimationFrame(tick);
      else if (mode === "sequence" && step < steps.length) {
        seek(0);
        setPinned({ step: step + 1, snapshot: viewed });
      } else setMode("stopped");
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [step, active?.animated, viewed, mode, playbackRun]);
  useEffect(() => {
    if (!drawer) return;
    const dismiss = (event: KeyboardEvent) => { if (event.key === "Escape") setDrawer(null); };
    window.addEventListener("keydown", dismiss);
    return () => window.removeEventListener("keydown", dismiss);
  }, [drawer]);

  const { title: activeTitle, icon: ActiveIcon } = active ? describe(active, steps[step - 2]) : { title: "初始状态", icon: Cuboid };
  return <div className="app">
    <header className="topbar">
      <div className="brand"><span className="brand-mark"><Boxes size={24}/></span><strong>AnGrid</strong></div>
      <span className="top-divider"/><span className="workspace-name">几何工作台</span>
      <div className="top-end"><span className="local-status"><i/>本地会话</span>
        <label className="branch"><GitBranch size={14}/>
          <select aria-label="切换分支" value={state.branch} disabled={busy}
            onChange={e => { followHead(); void act("history_switch", { branch: e.target.value }); }}>
            {state.branches.map(branch => <option key={branch} value={branch}>{branch}</option>)}</select></label></div>
    </header>
    <main>
      <div className="headline"><div className="headline-left"><h1>方块堆实验</h1>
        <div className="file">执行位置 · 第 {state.head} 步{pinned &&
          <button className="return-head" onClick={followHead}>返回当前步骤</button>}</div></div>
        <div className="headline-stats"><span><Box size={15}/><b>{cubes.length}</b> 个实体</span><span><Scan size={15}/><b>{current.selection.length}</b> 个选中</span></div>
      </div>
      {error && <p className="session-error" role="alert">{error}</p>}
      <div className="workbench">
        {drawer && <button className="scrim" aria-label="关闭面板" onClick={() => setDrawer(null)}/>}
        <aside aria-label="操作历史" className={`sidebar history ${drawer === "history" ? "open" : ""}`}>
          <div className="panel-heading"><History size={18}/><h2>操作历史</h2><span className="count">{steps.length}</span>
            <button className="close" aria-label="关闭操作历史" onClick={() => setDrawer(null)}><X/></button></div>
          <div className="history-actions" role="group" aria-label="更改执行位置">
            <button disabled={busy || !state.can_undo} onClick={() => moveHead("history_undo")}><Undo2 size={15}/>撤销</button>
            <button disabled={busy || !state.can_redo} onClick={() => moveHead("history_redo")}><Redo2 size={15}/>重做</button>
          </div>
          <ol className="history-list">{steps.map(s => {
            const { title, icon: Icon } = describe(s, steps[s.step - 2]);
            return <li key={s.step}><button className="history-row" aria-current={step === s.step ? "step" : undefined} onClick={() => choose(s.step)}>
              <span className="step-marker">{String(s.step).padStart(2, "0")}</span>
              <span className="row-body"><strong>{title}</strong><small>{s.status === "failed" && "失败 · "}{detail(s)}</small>
                {!viewingOtherBranch && s.step === state.head && <small className="head-marker">执行位置</small>}
                {!viewingOtherBranch && s.step > state.head && <small>已撤销</small>}</span><Icon size={16}/></button></li>;
          })}</ol>
          <button className="sequence" disabled={!steps.length} onClick={() => mode === "sequence" ? setMode("stopped") : play("sequence", true)}>
            {mode === "sequence" ? <Pause size={16}/> : <ListVideo size={17}/>}
            {mode === "sequence" ? "暂停连续播放" : "从此步连续播放"}</button>
          {pinned ? <button className="sequence" onClick={followHead}>返回执行位置进行编辑</button>
            : <GeometryControls frame={current} busy={busy} act={act}/>}
          <div className="world-meta"><h3><Cuboid size={15}/>世界参数</h3><dl>
            <div><dt>世界版本</dt><dd>v{current.version}</dd></div>
            <div><dt>格宽</dt><dd>{timeline.cellSize} m</dd></div>
            <div><dt>向上轴</dt><dd>+Z</dd></div></dl></div>
        </aside>
        <section className="center" aria-label="场景与回放">
          <div className="viewport-head"><h2><Box size={17}/>三维场景</h2>
            <div className="legend"><span><i/>实体</span><span><i/>选区</span></div>
            <div className="mobile-nav"><button aria-label="打开操作历史" onClick={() => setDrawer("history")}><History size={17}/></button>
              <button aria-label="打开调用记录" onClick={() => setDrawer("calls")}><MessageSquare size={17}/></button></div>
          </div>
          <div className="view">
            <Scene cubes={cubes} cellSize={timeline.cellSize} inspected={inspected} onInspect={setInspected} ghosts={ghosts}/>
            {picked && <div className="picked" aria-live="polite"><MousePointer2 size={15}/><span><strong>{picked.id}</strong>
              <small>世界下角 ({picked.corner.map(n => +n.toFixed(3)).join(", ")}) m</small></span>
              <button title="取消点选" onClick={() => setInspected(null)}><X size={14}/></button></div>}
          </div>
          <div className="player"><div className="player-header"><strong><ActiveIcon size={16}/>{activeTitle}</strong>
            <span className="player-status">{viewingOtherBranch && `浏览分支 ${timeline.branch} · `}{active?.animated ? `${Math.round(progress * 100)}%` : active ? "瞬时结果" : ""}</span></div>
            {active?.animated && <input aria-label="本步进度" type="range" min="0" max="100" step="1"
              style={{background: `linear-gradient(to right, var(--green) ${progress*100}%, #e1e7e5 ${progress*100}%)`}}
              value={Math.round(progress * 100)} onChange={e => { setMode("stopped"); setPinned({ step, snapshot: viewed }); seek(+e.target.value / 100); }}/>}
            <div className="player-nav">
              <button aria-label="上一步" title="上一步" disabled={!step} onClick={() => choose(step - 1)}><ChevronLeft size={17}/></button>
              <button className="play" aria-label={mode === "stopped" ? "播放本步" : "暂停播放"} disabled={!active?.animated && mode === "stopped"}
                onClick={() => mode === "stopped" ? play("single") : setMode("stopped")}>
                {mode === "stopped" ? <Play size={15} fill="currentColor"/> : <Pause size={15}/>}</button>
              <button aria-label="下一步" title="下一步" disabled={step === steps.length} onClick={() => choose(step + 1)}><ChevronRight size={17}/></button>
              {active?.animated && <button className="replay" title="从头重播本步" aria-label="从头重播本步" onClick={() => {
                seek(0); setPinned({ step, snapshot: viewed });
                setPlaybackRun(v => v + 1); setMode("single");
              }}><RotateCcw size={15}/></button>}
              <small>{active?.animated ? `${(2 * progress).toFixed(1)} / 2.0 s` : "查看结果"}</small>
              <span className="step-count">步骤 {step} / {steps.length}</span>
            </div>
          </div>
        </section>
        <aside aria-label="调用记录" className={`sidebar calls ${drawer === "calls" ? "open" : ""}`}>
          <div className="panel-heading"><MessageSquare size={17}/><h2>调用记录</h2>
            <button className="close" aria-label="关闭调用记录" onClick={() => setDrawer(null)}><X/></button></div>
          {active ? <div className="call-content"><h3><UserRound size={14}/>来源指令</h3>
            <blockquote>{active.source_message}</blockquote>
            <h3><Code2 size={15}/>工具调用</h3>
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
  const { snapshot, connectionError, actionError, busy, act } = useSession();
  if (!snapshot) return <main><h1>AnGrid 几何工作台</h1>
    <p role="status">{connectionError ? `正在重连本地会话 · ${connectionError}` : "正在读取本地会话…"}</p></main>;
  return <Workbench key={snapshot.state.session_id} snapshot={snapshot} busy={busy || !!connectionError} act={act}
    error={connectionError ? `会话连接中断 · ${connectionError}` : actionError}/>;
}

createRoot(document.getElementById("root")!).render(<App/>);
