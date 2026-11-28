import { useEffect, useRef, useState } from "react";
import { ChevronFirst, ChevronLast, ChevronLeft, ChevronRight, Pause, Play } from "lucide-react";
import { documentId } from "../../api/documents";
import { worldPoint } from "../../geometry/pose";
import { decodeMorton, type Vec3 } from "../../model/replay";
import type { TraversalEvent, TraversalTrace, VisualizationReceipt, VisualizationTarget } from "../../model/visualization";
import { dimension } from "./spatialReview";
import { explainTraversal, occupancy, projectionOutcome, traversalCellLocation } from "./traversalExplanation";

const PAGE_SIZE = 128;
const operations: Record<string, string> = {"geometry-select-cells": "体素选区", "geometry-measure-cells": "体素测量",
  "geometry-check-cell-passage": "空域贯通"};
const actions: Record<string, string> = {
  visit: "访问", read: "读取", expand: "展开", descend: "进入子格", prune: "剪枝",
  accept: "接受", select: "选中", reject: "排除", emit: "输出", stop: "停止", defer: "留待续查", accumulate: "累计体积",
  search: "搜索空域", path: "核对路径",
};
const reasons: Record<string, string> = {
  selection_covered: "已遍历选区", outside_slice: "切片范围之外", outside_selection: "选区之外", target_depth: "已到目标深度",
  confirmed_empty_path: "全程经过已证空格", path_uses_uncertain_cells: "路径经过待核实格",
  contact_budget_reached: "共面邻接检查达到预算", no_possible_path: "限定域内没有连接两端面的路径",
};

interface EventPage {offset: number; total: number; events: TraversalEvent[]}
export interface TraversalSequence {
  playing: boolean;
  onPlayingChange: (playing: boolean) => void;
  onFinish: (issue?: string) => void;
}
interface Props {
  callId: number;
  receipt: VisualizationReceipt;
  result?: unknown;
  trace: TraversalTrace;
  onVisualization?: (receipt: VisualizationReceipt) => void | Promise<string | undefined>;
  sequence?: TraversalSequence;
}

function eventTarget(trace: TraversalTrace, address: Pick<TraversalEvent, "depth" | "morton">): VisualizationTarget[] {
  const {depth, morton} = address;
  if (depth == null || !Number.isInteger(depth) || depth < 0 || depth > 17 ||
      morton == null || !Number.isSafeInteger(morton) || morton < 0 || morton >= 8 ** depth) return [];
  const {origin_m: origin, root_size_m: size} = trace.tree;
  const width = size / 2 ** depth;
  const indices = decodeMorton(morton, depth);
  const endpoint = (end: number) => indices.map((component, axis) => origin[axis] + (component + end) * width) as Vec3;
  return [{entity_id: trace.entity_id, part_id: trace.part_id, depth, morton, role: "subject",
    ...(trace.translation_m && trace.rotation_axes && {world_pose: {translation: trace.translation_m, axes: trace.rotation_axes}}),
    local_bounds_m: {min: endpoint(0), max: endpoint(1)}}];
}

function passageEvidence(trace: TraversalTrace, event: TraversalEvent, current?: VisualizationTarget) {
  if (!trace.passage) return;
  const region = eventTarget(trace, trace.passage.region)[0];
  const bounds = region?.local_bounds_m;
  const pose = region?.world_pose;
  if (!bounds || !pose) return;
  const normal = "xyz".indexOf(trace.passage.axis);
  const u = (normal + 1) % 3, v = (normal + 2) % 3;
  const polygons = [bounds.min[normal], bounds.max[normal]].map(end =>
    [[0, 0], [1, 0], [1, 1], [0, 1]].map(([i, j]) => {
      const p: Vec3 = [...bounds.min];
      p[normal] = end;
      p[u] = i ? bounds.max[u] : bounds.min[u];
      p[v] = j ? bounds.max[v] : bounds.min[v];
      return worldPoint(pose, p);
    }));
  const segments: [Vec3, Vec3][] = [];
  const previous = event.previous_cell && eventTarget(trace, event.previous_cell)[0]?.local_bounds_m;
  const next = current?.local_bounds_m;
  if (previous && next) {
    // Each half of this polyline stays inside its own cube, including coarse/fine neighbors.
    const midpoint = (a: number, b: number) => (a + b) / 2;
    const center = (b: typeof previous) => b.min.map((lo, i) => midpoint(lo, b.max[i])) as Vec3;
    const face = next.min.map((lo, i) => midpoint(Math.max(lo, previous.min[i]),
      Math.min(next.max[i], previous.max[i]))) as Vec3;
    const crossing = worldPoint(pose, face);
    segments.push([worldPoint(pose, center(previous)), crossing], [crossing, worldPoint(pose, center(next))]);
  }
  return {polygons, segments};
}

export default function TraversalPlayback({callId, receipt, result, trace, onVisualization, sequence}: Props) {
  const [index, setIndex] = useState(0);
  const [page, setPage] = useState<EventPage>();
  const [localPlaying, setLocalPlaying] = useState(false);
  const playing = sequence?.playing ?? localPlaying;
  const [delay, setDelay] = useState(sequence ? 150 : 600);
  const [error, setError] = useState("");
  const [issue, setIssue] = useState("");
  const [drawn, setDrawn] = useState(-1);
  const [retry, setRetry] = useState(0);
  const panel = useRef<HTMLElement>(null);
  const context = useRef({receipt, trace, onVisualization, sequence});
  context.current = {receipt, trace, onVisualization, sequence};
  const count = trace.event_count;
  const offset = Math.floor(index / PAGE_SIZE) * PAGE_SIZE;
  const event = page?.offset === offset ? page.events[index - offset] : undefined;
  const atoms = trace.atoms ?? [];
  const atom = atoms.find(item => item.start <= index && index < item.start + item.count);
  const explanation = event && (explainTraversal(trace, event) || (event.reason && (reasons[event.reason] ?? event.reason)));
  const location = event && traversalCellLocation(trace, event);
  const projection = trace.operation === "geometry-measure-cells" && projectionOutcome(result);
  const volumes = [["本格贡献", event?.volume_delta_m3], ["已累计各格的小计", event?.volume_total_m3]] as const;

  function setPlaying(next: boolean) {
    const owner = context.current.sequence;
    if (owner) owner.onPlayingChange(next);
    else setLocalPlaying(next);
  }

  useEffect(() => {
    if (count < 1) return;
    const controller = new AbortController();
    setError("");
    async function load() {
      try {
        const url = "/api/documents/" + encodeURIComponent(documentId) + "/calls/" + callId + "/events";
        const response = await fetch(url + "?offset=" + offset + "&limit=" + PAGE_SIZE, {
          signal: AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]), cache: "no-store",
        });
        if (!response.ok) throw new Error("事件记录读取失败（HTTP " + response.status + "）");
        const batch: EventPage = await response.json();
        if (batch.offset !== offset || batch.total !== count || !Array.isArray(batch.events) ||
            batch.events.length !== Math.min(PAGE_SIZE, count - offset)) throw new Error("事件分页与调用回执不一致");
        if (!controller.signal.aborted) setPage(batch);
      } catch (failure) {
        if (controller.signal.aborted) return;
        setError(String(failure));
      }
    }
    void load();
    return () => controller.abort();
  }, [callId, count, offset, retry]);

  useEffect(() => {
    if (!event) return;
    let current = true;
    const {receipt: saved, trace: tree, onVisualization: show} = context.current;
    const targets = eventTarget(tree, event);
    const frame: VisualizationReceipt = {...saved, cells: undefined, evidence: passageEvidence(tree, event, targets[0]), motion: undefined,
      targets, traversal_event: {call_id: callId, index, action: event.action, reason: event.reason}};
    setDrawn(-1);
    setIssue("");
    async function draw() {
      if (!current) return;
      const problem = await show?.(frame);
      if (!current) return;
      if (problem) setIssue(problem);
      else setDrawn(index);
    }
    void draw().catch(failure => {
      if (current) setIssue(String(failure));
    });
    return () => { current = false; };
  }, [callId, index, event]);

  useEffect(() => {
    if (!playing) return;
    const problem = error || issue;
    if (!problem && count && (drawn !== index || !event)) return;
    const timer = window.setTimeout(() => {
      if (problem || index + 1 >= count) {
        if (context.current.sequence) context.current.sequence.onFinish(problem || undefined);
        else setLocalPlaying(false);
      } else setIndex(index + 1);
    }, problem ? 0 : delay);
    return () => window.clearTimeout(timer);
  }, [playing, drawn, index, count, event, issue, error, delay]);

  useEffect(() => {
    if (!playing) return;
    const pause = () => { if (document.hidden) setPlaying(false); };
    const pauseOnNavigation = (e: Event) => {
      if (!context.current.sequence && e.target instanceof Node && !panel.current?.contains(e.target)) setPlaying(false);
    };
    document.addEventListener("visibilitychange", pause);
    document.addEventListener("pointerdown", pauseOnNavigation, true);
    document.addEventListener("keydown", pauseOnNavigation, true);
    return () => {
      document.removeEventListener("visibilitychange", pause);
      document.removeEventListener("pointerdown", pauseOnNavigation, true);
      document.removeEventListener("keydown", pauseOnNavigation, true);
    };
  }, [playing]);

  function seek(next: number) { setPlaying(false); setIndex(next); }
  function togglePlayback() {
    if (!playing && index === count - 1) setIndex(0);
    setPlaying(!playing);
  }
  return <section ref={panel} className="traversal-player" aria-label="递归事件回放" data-event-index={event ? index : undefined}
    data-event-action={event?.action} data-event-depth={event?.depth} data-event-morton={event?.morton}>
    <header><strong>{operations[trace.operation] ?? trace.operation} · 递归事件</strong><output>{count ? index + 1 : 0} / {count}</output></header>
    <p>输入选区 <strong>{trace.entity_id} / {trace.part_id}</strong>{trace.passage && " · 查找连通局部 " + trace.passage.axis.toUpperCase() + " 轴两个端面的空格路径"}</p>
    {error ? <p role="alert">{error} <button type="button" onClick={() => setRetry(value => value + 1)}>重试</button></p>
      : event ? <>
        <p aria-label="当前计算"><strong>{actions[event.action] ?? event.action}
          {event.state && " · " + (occupancy[event.state] ?? event.state)}</strong>{"　"}{explanation}</p>
        {location && <small aria-label="当前高亮格位置">{location}</small>}
        <small>{event.depth != null && event.morton != null && <>八叉树地址 D{event.depth} / Morton {event.morton}</>}
          {atom && <> · {atom.label} · 原子步骤 {index - atom.start + 1} / {atom.count}</>}</small>
      </> : <p role="status">{count ? "正在读取事件…" : "本次调用没有记录事件"}</p>}
    {(event?.volume_delta_m3 || event?.volume_total_m3) && <>
      <p aria-label="本格与小计">{volumes.map(([label, interval]) => interval &&
        label + "约 [" + interval.map(dimension).join(", ") + "] m³").filter(Boolean).join(" · ")}</p>
      <details><summary>查看原始体积区间</summary><dl aria-label="事件体积证据">{volumes.map(([label, interval]) => interval &&
        <div key={label}><dt>{label}</dt><dd>[{interval[0]}, {interval[1]}] m³</dd></div>)}</dl></details>
    </>}
    {count > 1 && <label className="traversal-atom">逐格播放速度
      <select value={delay} onChange={e => setDelay(Number(e.target.value))}>
        <option value={600}>慢速</option><option value={150}>常速</option><option value={40}>快速</option>
      </select>
    </label>}
    {atoms.length === 1 && <div className="traversal-atom">原子操作 · {atoms[0].label}</div>}
    {atoms.length > 1 && <label className="traversal-atom">原子操作
      <select aria-label="原子操作" value={atom?.start ?? ""} onChange={e => seek(Number(e.target.value))}>
      {atoms.map(item => <option key={item.start + ":" + item.operation} value={item.start} disabled={!item.count}>
        {item.label}（{item.count} 个事件）</option>)}</select>
    </label>}
    {count > 0 && <>
      <input type="range" aria-label="事件序号" min={1} max={count} step={1} value={index + 1}
        onChange={e => seek(Number(e.target.value) - 1)}/>
      <div className="traversal-buttons">
        <button type="button" aria-label="首个事件" title="首个事件" disabled={index === 0}
          onClick={() => seek(0)}><ChevronFirst size={16}/></button>
        <button type="button" aria-label="上一个事件" title="上一个事件" disabled={index === 0}
          onClick={() => seek(index - 1)}><ChevronLeft size={16}/></button>
        {!sequence && <button type="button" aria-label={playing ? "暂停事件" : "播放事件"} disabled={count < 2 || !!error}
          onClick={togglePlayback}>{playing ? <Pause size={14}/> : <Play size={14}/>} {playing ? "暂停" : "播放"}</button>}
        <button type="button" aria-label="下一个事件" title="下一个事件" disabled={index + 1 >= count}
          onClick={() => seek(index + 1)}><ChevronRight size={16}/></button>
        <button type="button" aria-label="最后一个事件" title="最后一个事件" disabled={index + 1 >= count}
          onClick={() => seek(count - 1)}><ChevronLast size={16}/></button>
      </div>
    </>}
    {projection && <details><summary>投影面积与方向支撑 · 最终回执</summary><p>{projection}</p></details>}
    {trace.passage && <p data-passage-status={trace.passage.status}>最终回执 · <strong>{{
      through: "确认贯通", blocked: "确认阻断", unresolved: "贯通未决"}[trace.passage.status]}</strong>
      {" · " + (reasons[trace.passage.stop_reason] ?? trace.passage.stop_reason)}</p>}
    <small>{[trace.visited_nodes != null && "共访问 " + trace.visited_nodes + " 格",
      trace.selected_count != null && "共选中 " + trace.selected_count + " 格",
      !trace.traversal_complete && "遍历未完成", !trace.capture_complete && "仅保留部分事件"].filter(Boolean).join(" · ")}</small>
    {issue && <p role="status">{issue}</p>}
  </section>;
}
