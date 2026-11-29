import { useEffect, useMemo, useRef, useState } from "react";
import { ChevronLeft, ChevronRight, Pause, Play, X } from "lucide-react";
import { useLayoutEffect } from "react";
import type { VisualizationReceipt } from "../../model/visualization";
import type { Summary } from "../../api/session";
import { operationTitle, useToolCatalog } from "../tools/toolCatalog";
import type { ReportedPartLabels } from "./spatialReview";
import type { RecordedCall } from "./RecentCallHistory";
import { callTargetLabel } from "./spatialReview";
import { operationEventVisualization, parseReplayOperation, type ReplayAgentEvent } from "./replayTimeline";
import OperationEventPlayback from "./OperationEventPlayback";
import DecisionDetails from "./DecisionDetails";
import { flashFrameMs, flashFramesPerSecond } from "./playbackEvents";
import { buildReplayBatches } from "./replayBatches";
import { observationReads } from "./observationReads";
import SelectionSources from "./SelectionSources";

export interface HistoryItem {
  id?: string;
  kind?: "operation" | "agent";
  timestamp?: number;
  branch: string;
  step: number;
  edit?: Summary;
  call?: RecordedCall;
  agentEvent?: ReplayAgentEvent;
}

export interface HistoryRun {
  items: HistoryItem[];
  index: number;
  playing: boolean;
  finished: boolean;
  replay: number;
  followLive: boolean;
  liveAvailable: boolean;
  scope: {branch: string; step: number; traceIds: string[]; notesComplete?: boolean};
  traceScope?: string;
  initialCallId?: number;
}

function agentLabel(event: ReplayAgentEvent) {
  if (event.role === "user") return "题目";
  return event.event_type === "progress" ? "AI 阶段说明" : "AI 答复";
}

function callTitle(call: RecordedCall | undefined, edit: Summary | undefined, tools: Parameters<typeof operationTitle>[0]) {
  if (call) return operationTitle(tools, call.tool, call.title);
  if (edit) return operationTitle(tools, edit.tool);
  return "操作";
}

function timelineLabel(item: HistoryItem, tools: Parameters<typeof operationTitle>[0]) {
  if (item.agentEvent) return agentLabel(item.agentEvent);
  return callTitle(item.call, item.edit, tools);
}

function object(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {};
}

function liveProgressReceipt(call: RecordedCall): VisualizationReceipt | null {
  const receipt = call.visualization;
  const progress = call.progress;
  if (!receipt?.snapshot || !progress) return null;
  return operationEventVisualization(receipt, call.id, object(progress.event), Number(progress.event_count ?? 0));
}

function progressDescription(call: RecordedCall): string {
  const progress = object(call.progress);
  const event = object(progress.event);
  const names: Record<string, string> = {
    visit: "访问候选格", expand: "展开候选格", reject: "排除空格", prune: "剪枝", measure: "更新距离",
  };
  const action = names[String(event.action)] ?? String(event.action ?? "搜索中");
  const count = typeof progress.event_count === "number" ? ` · ${progress.event_count.toLocaleString("zh-CN")} 个事件` : "";
  const pairs = typeof event.pair_tests === "number" ? ` · 已检查 ${event.pair_tests.toLocaleString("zh-CN")} 对` : "";
  const lower = typeof event.lower_bound_m === "number" ? ` · 距离下界 ${Number(event.lower_bound_m.toPrecision(5))} m` : "";
  const upper = typeof event.upper_witness_m === "number" ? ` · 材料见证上界 ${Number(event.upper_witness_m.toPrecision(5))} m` : "";
  return action + count + pairs + lower + upper;
}

export default function HistoryPlayback({run, labels, step, tip, ready, animated, flashPlayback, pathPresented, onFlash, onEdit, onProgress, show, onIndex, onPlaying, onFinish, onClose, onReceipt, onPresent}: {
  run: HistoryRun;
  labels: ReportedPartLabels;
  step: number;
  tip: number;
  ready: boolean;
  animated: boolean;
  flashPlayback: boolean;
  pathPresented: boolean;
  onFlash: (enabled: boolean) => void;
  onEdit: (item: HistoryItem) => void;
  onProgress: (fraction: number) => void;
  show: (receipt: VisualizationReceipt) => Promise<string | undefined>;
  onIndex: (i: number, playing?: boolean) => void;
  onPlaying: (playing: boolean) => void;
  onFinish: (issue?: string, through?: number) => void;
  onClose: () => void;
  onReceipt: (id: string) => void;
  onPresent: (item: HistoryItem) => void;
}) {
  const {tools} = useToolCatalog();
  const batches = useMemo(() => buildReplayBatches(run.items, tools), [run.items, tools]);
  const calls = useMemo(() => run.items.flatMap(item => item.call ? [item.call] : []), [run.items]);
  const reads = useMemo(() => observationReads(calls), [calls]);
  const [detailCall, setDetailCall] = useState<number | undefined>(run.initialCallId);
  const [timelineOpen, setTimelineOpen] = useState(false);
  const group = batches.get(run.index);
  const detailed = group && detailCall !== undefined && group.rows.some(row => run.items[row.index].call?.id === detailCall);
  const overview = detailed ? undefined : group;
  const pageSamples = overview?.samplePages;
  const item = run.items[pageSamples ? run.index : overview?.representative ?? run.index];
  useLayoutEffect(() => onPresent(item), [item, onPresent]);
  const first = overview?.start ?? run.index;
  const last = overview?.end ?? run.index;
  const nextPage = pageSamples?.find(index => index > run.index);
  const through = nextPage === undefined ? last : nextPage - 1;
  const {edit, call, agentEvent} = item;
  const noteType = agentEvent?.event_type;
  const receipt = call?.visualization;
  const read = call && reads.get(call.id);
  const editedContour = edit && (receipt?.evidence?.polygons?.length || receipt?.material_view?.kind === "cut") && !animated;
  const trace = receipt?.operation_trace;
  const [traceCall, setTraceCall] = useState<number | null>(null);
  const choosing = !!receipt?.decision && traceCall !== call?.id;
  const hasEvents = !overview && !!call && !!receipt && (!!trace || (call.progress_event_count ?? 0) > 0);
  const hasEventPlayback = hasEvents && !choosing;
  const callbacks = useRef({onEdit, onProgress, show, onFinish});
  callbacks.current = {onEdit, onProgress, show, onFinish};
  const drawing = useRef<Promise<string | undefined>>(Promise.resolve(undefined));

  useEffect(() => {
    if (editedContour && receipt?.snapshot && call) {
      drawing.current = callbacks.current.show({...receipt, review_call_id: call.id, review_tool: call.tool});
    } else if (agentEvent || edit) callbacks.current.onEdit(item);
    else if (!hasEventPlayback && call?.status === "running" && call.progress) {
      const progress = liveProgressReceipt(call);
      if (progress) drawing.current = callbacks.current.show({...progress, review_call_id: call.id, review_tool: call.tool});
    } else if (!hasEventPlayback && receipt?.snapshot) {
      drawing.current = callbacks.current.show({...receipt, review_call_id: call?.id, review_tool: call?.tool});
    }
  }, [item.id, item.branch, item.step, noteType, edit, receipt, call, hasEventPlayback, editedContour]);

  useEffect(() => {
    if (!run.playing || call?.status === "running" || hasEventPlayback || ((edit || agentEvent) && !ready)) return;
    if (receipt?.translation_path && !pathPresented) return;
    let frame = 0;
    let timer: number | undefined;
    let cancelled = false;
    async function start() {
      const startedAt = performance.now();
      if ((!edit || editedContour) && !agentEvent && receipt?.snapshot) await drawing.current;
      if (cancelled) return;
      const duration = receipt?.translation_path ? (flashPlayback ? 90 : 1100) :
        flashPlayback ? flashFrameMs : receipt?.material_view?.kind === "cut" ? 3200 : pageSamples ? 1300 : overview ? 4000 : edit ? (animated ? 2000 : 650) : agentEvent
        ? agentEvent.event_type === "progress" ? 4200 : 5200 : receipt?.evidence_summary ? 6000 : 3500;
      if (!edit || !animated) {
        if (edit) callbacks.current.onProgress(1);
        const remaining = flashPlayback && !receipt?.translation_path ? Math.max(0, duration - (performance.now() - startedAt)) : duration;
        timer = window.setTimeout(() => callbacks.current.onFinish(undefined, through), remaining);
        return;
      }
      const startTime = performance.now();
      function tick(now: number) {
        const fraction = Math.min(1, (now - startTime) / duration);
        if (edit) callbacks.current.onProgress(fraction);
        if (fraction === 1) callbacks.current.onFinish(undefined, last);
        else frame = requestAnimationFrame(tick);
      }
      frame = requestAnimationFrame(tick);
    }
    void start();
    return () => { cancelled = true; cancelAnimationFrame(frame); window.clearTimeout(timer); };
  }, [item.id, item.branch, item.step, call?.status, run.playing, hasEventPlayback, edit, editedContour, noteType, ready, animated, receipt, flashPlayback, !!overview, !!pageSamples, through, last, pathPresented]);

  const title = callTitle(call, edit, tools);
  const target = call && callTargetLabel(call, labels);
  const parsed = call ? parseReplayOperation(call, title) : null;
  const activeLabel = overview ? `${title} · ${overview.rows.length} 次` : agentEvent ? agentLabel(agentEvent) : read?.title || target || parsed?.intent || title;
  return <section className="history-playback" aria-label="操作过程回放" data-call-id={call?.id} data-play-index={run.index}>
    {run.items.length > 1 && <details className="replay-timeline" aria-label="执行时间线" onToggle={event => setTimelineOpen(event.currentTarget.open)}>
      <summary>执行时间线</summary>
      {timelineOpen && <ol>{run.items.map((entry, index) => {
        const entryGroup = batches.get(index);
        const grouped = entryGroup && !(detailed && entryGroup === group);
        if (grouped && index !== entryGroup.start) return null;
        const eventText = entry.agentEvent?.content.replace(/\s+/gu, " ").trim();
        const entryTitle = timelineLabel(entry, tools);
        const summary = entry.call?.visualization?.result_summary;
        return <li key={entry.id ?? entry.call?.id ?? `${entry.branch}-${entry.step}-${index}`}>
          <button type="button" aria-current={index === first ? "step" : undefined}
            data-kind={entry.agentEvent ? "agent" : "operation"} data-status={entry.call?.status}
            onClick={() => onIndex(index, false)} title={grouped ? entryGroup.summary : eventText || summary || entryTitle}>
            <span>{entry.call && reads.get(entry.call.id)?.title || entryTitle}{grouped && ` · ${entryGroup.rows.length} 次`}</span><small>{grouped ? entryGroup.summary : eventText || (entry.call && reads.get(entry.call.id)?.detail) || summary || entry.call?.source_message || entry.edit?.source_message}</small>
          </button>
        </li>;
      })}</ol>}
    </details>}
    <header><strong>{activeLabel}</strong>
      {!overview && call && <button className="history-receipt" onClick={() => onReceipt(String(call.id))}>调用 #{call.id}</button>}
      <button title="退出过程回放" aria-label="退出过程回放" onClick={onClose}><X size={15}/></button>
    </header>
    {agentEvent && <div className="replay-agent-note" data-role={agentEvent.role}><strong>{activeLabel}</strong><p>{agentEvent.content}</p></div>}
    {overview && <section key={run.items[first].id} className="replay-batch" aria-label="连续检查概览">
      <p>{overview.summary}</p>
      {pageSamples ? <small>当前显示本组第 {run.index - first + 1} 页 · {receipt?.result_summary} · 调用 #{call?.id}</small> :
        <small>场景示例 · {target || call?.source_message} · 调用 #{call?.id}</small>}
      <details onToggle={event => {if (event.currentTarget.open && run.playing) onPlaying(false);}}>
        <summary>查看 {overview.rows.length} 次调用</summary>
        <ol>{overview.rows.map(row => {
          const member = run.items[row.index].call!;
          return <li key={member.id}><button type="button" data-call-id={member.id} onClick={() => {
            setDetailCall(member.id);
            onIndex(row.index, false);
          }}>
            <span>{row.targets}</span><span>{row.result}</span><small>#{member.id}</small>
          </button></li>;
        })}</ol>
      </details>
      <button type="button" onClick={() => {
        setDetailCall(run.items[first].call!.id);
        onIndex(first, true);
      }}>逐条播放</button>
    </section>}
    {detailed && group && <button type="button" className="batch-overview-link" onClick={() => {
      setDetailCall(undefined);
      onIndex(group.start, false);
    }}>返回本组概览</button>}
    {!overview && call && parsed && <div className="replay-operation-summary" data-status={call.status}>
      <strong>{title}</strong>{parsed.intent !== title && <p>{parsed.intent}</p>}
      <SelectionSources calls={calls} trace={call.trace_id} id={call.id} onReceipt={onReceipt}/>
      {read && <p className="review-result">源三角面 · {read.detail}</p>}
      {parsed.parameters.length > 0 && <details><summary>本次输入</summary><ul>{parsed.parameters.map(parameter => <li key={parameter}>{parameter}</li>)}</ul></details>}
      {parsed.conclusion && <p className="review-result">{parsed.conclusion}</p>}
      {parsed.evidence && <p className="review-evidence">{parsed.evidence}</p>}
      {call.status === "running" && <p>{call.progress ? progressDescription(call) : "工具正在执行，暂未保存算法进度。"}</p>}
      {call.status === "failed" && call.error && <p role="alert">{call.error}</p>}
      {call.stages?.length ? <details className="replay-call-stages"><summary>工具执行阶段</summary><ol>{call.stages.map((stage, index) => <li key={`${stage.name}-${index}`}><span>{stage.name}{stage.handler ? ` · ${stage.handler}` : ""}</span>{stage.at && <time>+{Math.max(0, Date.parse(stage.at) - Date.parse(call.started_at))} ms</time>}</li>)}</ol></details> : null}
    </div>}
    {!call && edit && <p>{edit.source_message || title}</p>}
    {hasEvents && receipt?.decision && <button type="button" className="log-link"
      onClick={() => {onPlaying(false); setTraceCall(choosing ? call.id : null);}}>
      {choosing ? "查看选择前的计算过程" : "返回选择结果"}</button>}
    {!overview && choosing && call && receipt && <DecisionDetails key={`decision-${call.id}`} receipt={receipt}
      onPause={() => onPlaying(false)} onInspect={frame => void show({...frame, review_call_id: call.id, review_tool: call.tool})}/>}
    <nav aria-label="操作过程导航">
      <button title="上一项操作" aria-label="上一项操作" disabled={!first} onClick={() => onIndex(first - 1)}><ChevronLeft size={16}/></button>
      <button aria-label={run.playing ? "暂停过程回放" : run.finished ? "重新播放过程" : "继续过程回放"} onClick={() => onPlaying(!run.playing)}>{run.playing ? <Pause size={15}/> : <Play size={15}/>} {run.playing ? "暂停" : run.finished ? "重播" : "播放"}</button>
      <button type="button" className="replay-flash-toggle" aria-pressed={flashPlayback}
        aria-label={flashPlayback ? "关闭快闪播放" : "开启快闪播放"} title={flashPlayback ? "关闭快闪播放" : `快闪播放，每秒约 ${flashFramesPerSecond} 个画面`}
        onClick={() => {
          onFlash(!flashPlayback);
          if (!flashPlayback && !run.playing) onPlaying(true);
        }}>{flashPlayback && run.playing ? "快闪中" : "快闪"}</button>
      <button title="下一项操作" aria-label="下一项操作" disabled={last + 1 >= run.items.length} onClick={() => onIndex(last + 1)}><ChevronRight size={16}/></button>
      <small>{item.branch} · <span className="step-count">步骤 {step} / {tip}</span> · 操作 {first + 1}{overview && `–${last + 1}`} / {run.items.length}{flashPlayback && ` · 约 ${flashFramesPerSecond} 画面/秒`}</small>
    </nav>
    {hasEventPlayback && receipt && call && <OperationEventPlayback key={`events-${call.id}`} call={call}
      receipt={{...receipt, review_call_id: call.id, review_tool: call.tool}} onVisualization={show}
      sequence={{playing: run.playing, onPlayingChange: onPlaying, onFinish, mode: flashPlayback ? "flash" : "normal"}}/>}
    {!overview && trace && (receipt?.result_summary || receipt?.evidence_summary) && <details key={`result-${call?.id}`} className="history-result"><summary>查看本次结果与依据</summary>{receipt.result_summary && <p>{receipt.result_summary}</p>}{receipt.evidence_summary && <p>{receipt.evidence_summary}</p>}</details>}
  </section>;
}
