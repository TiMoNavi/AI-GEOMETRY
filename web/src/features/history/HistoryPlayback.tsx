import { useEffect, useRef } from "react";
import { ChevronLeft, ChevronRight, Pause, Play, X } from "lucide-react";
import type { VisualizationReceipt } from "../../model/visualization";
import type { Summary } from "../../api/session";
import { callTargetLabel, fields, type ReportedPartLabels } from "./spatialReview";
import type { RecordedCall } from "./RecentCallHistory";
import TraversalPlayback from "./TraversalPlayback";

export interface HistoryItem {
  branch: string; step: number; edit?: Summary; call?: RecordedCall;
}
export interface HistoryRun { items: HistoryItem[]; index: number; playing: boolean; finished: boolean; replay: number }

function algorithmGranularity(call: RecordedCall, receipt: VisualizationReceipt) {
  if (receipt.operation_trace) return "格尺度随回放事件变化，当前格地址和边长显示在逐格回放中。";
  const result = fields(call.result);
  const candidates = call.tool === "geometry-measure-cell-clearance"
    ? receipt.targets.filter(target => target.depth !== undefined && target.local_bounds_m).map(target => {
      const bounds = target.local_bounds_m!;
      const width = bounds.max[0] - bounds.min[0];
      return `${target.part_id ?? target.entity_id} D${target.depth} · ${Number(width.toPrecision(6))} m`;
    }) : [];
  const materialSides = [fields(result.moving), fields(result.fixed)];
  const finest = materialSides.map(side => side.finest_cell_size_m)
    .filter((value): value is number => typeof value === "number" && Number.isFinite(value) && value > 0);
  const details = [
    candidates.length && "最终下界候选格 " + candidates.join("，"),
    finest.length && "材料覆盖回执所报最细格宽 " + [...new Set(finest)].map(width =>
      Number(width.toPrecision(6)) + " m").join(" / "),
  ].filter(Boolean);
  return [...details, "这次没有逐格事件序列，连续回放展示已记录的格尺度摘要与结果，不重现完整访问顺序。"].join(" ");
}

export default function HistoryPlayback({run, labels, step, tip, ready, animated, onEdit, onProgress, show, onIndex, onPlaying, onFinish, onClose, onReceipt}: {
  run: HistoryRun; labels: ReportedPartLabels; step: number; tip: number; ready: boolean; animated: boolean;
  onEdit: (item: HistoryItem) => void; onProgress: (fraction: number) => void;
  show: (receipt: VisualizationReceipt) => Promise<string | undefined>;
  onIndex: (i: number) => void; onPlaying: (playing: boolean) => void;
  onFinish: (issue?: string) => void; onClose: () => void;
  onReceipt: (id: string) => void;
}) {
  const item = run.items[run.index];
  const {edit, call} = item;
  const receipt = call?.visualization;
  const trace = edit ? undefined : receipt?.operation_trace;
  const callbacks = useRef({onEdit, onProgress, show, onFinish});
  callbacks.current = {onEdit, onProgress, show, onFinish};
  const elapsed = useRef(0);
  const drawing = useRef<Promise<string | undefined>>(Promise.resolve(undefined));
  useEffect(() => {
    elapsed.current = 0;
    if (edit) callbacks.current.onEdit(item);
    else if (!trace && receipt) drawing.current = callbacks.current.show({...receipt,
      review_call_id: call?.id, review_tool: call?.tool});
  }, [item, edit, receipt, trace]);
  useEffect(() => {
    if (!run.playing || trace || (edit && !ready)) return;
    let frame = 0, cancelled = false;
    async function start() {
      const issue = edit ? undefined : await drawing.current;
      if (cancelled) return;
      if (issue) { callbacks.current.onFinish(issue); return; }
      let last = performance.now();
      const duration = edit ? (animated ? 2000 : 650) : receipt?.evidence_summary ? 6000 : 3500;
      function tick(now: number) {
        elapsed.current += now - last;
        last = now;
        const fraction = Math.min(1, elapsed.current / duration);
        if (edit) callbacks.current.onProgress(fraction);
        if (fraction === 1) callbacks.current.onFinish();
        else frame = requestAnimationFrame(tick);
      }
      frame = requestAnimationFrame(tick);
    }
    void start();
    return () => {cancelled = true; cancelAnimationFrame(frame);};
  }, [item, run.playing, trace, edit, ready, animated]);
  const target = call && callTargetLabel(call, labels);
  return <section className="history-playback" aria-label="操作过程回放" data-call-id={call?.id} data-play-index={run.index}>
    <header><strong>{target || edit?.source_message || call?.title || call?.tool || edit?.tool}</strong>
      {call && <button className="history-receipt" onClick={() => onReceipt(String(call.id))}>调用 #{call.id}</button>}
      <button title="退出过程回放" aria-label="退出过程回放" onClick={onClose}><X size={15}/></button></header>
    {call?.source_message && <p>{call.source_message}</p>}
    {!trace && !edit && call?.error && <p>{call.error}</p>}
    {!trace && !edit && receipt?.result_summary && <div className="history-calculation">
      <strong>计算结果</strong><p>{receipt.result_summary}</p>
    </div>}
    {!trace && !edit && receipt?.evidence_summary && <div className="history-calculation">
      <strong>计算依据</strong><p>{receipt.evidence_summary}</p>
    </div>}
    {!trace && !edit && call && receipt && <div className="history-calculation">
      <strong>算法粒度</strong><p>{algorithmGranularity(call, receipt)}</p>
    </div>}
    <nav aria-label="操作过程导航">
      <button title="上一项操作" aria-label="上一项操作" disabled={!run.index} onClick={() => onIndex(run.index - 1)}><ChevronLeft size={16}/></button>
      <button aria-label={run.playing ? "暂停过程回放" : run.finished ? "重新播放过程" : "继续过程回放"} onClick={() => onPlaying(!run.playing)}>
        {run.playing ? <Pause size={15}/> : <Play size={15}/>} {run.playing ? "暂停" : run.finished ? "重播" : "播放"}</button>
      <button title="下一项操作" aria-label="下一项操作" disabled={run.index + 1 >= run.items.length} onClick={() => onIndex(run.index + 1)}><ChevronRight size={16}/></button>
      <small>{item.branch} · <span className="step-count">步骤 {step} / {tip}</span> · 操作 {run.index + 1} / {run.items.length}</small>
    </nav>
    {trace && receipt && call && <TraversalPlayback key={call.id} callId={call.id}
      receipt={{...receipt, review_call_id: call.id, review_tool: call.tool}} trace={trace} onVisualization={show}
      sequence={{playing: run.playing, onPlayingChange: onPlaying, onFinish}}/>}
    {trace && (receipt?.result_summary || receipt?.evidence_summary) && <details key={"result-" + call?.id} className="history-result">
      <summary>查看本次结果与依据</summary>
      {receipt.result_summary && <p>{receipt.result_summary}</p>}
      {receipt.evidence_summary && <p>{receipt.evidence_summary}</p>}
    </details>}
  </section>;
}
