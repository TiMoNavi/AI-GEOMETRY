import { useEffect, useMemo, useRef, useState } from "react";
import { ChevronFirst, ChevronLast, ChevronLeft, ChevronRight, Pause, Play } from "lucide-react";
import { documentId } from "../../api/documents";
import type { VisualizationReceipt } from "../../model/visualization";
import { dimension, fields } from "./spatialReview";
import { operationEventVisualization } from "./replayTimeline";
import { eventPageCovers, pageSize, playbackAdvance, playbackPrefetchOffsets, readEventPage, samplePositions, sampleThreshold, type EventPage, type PlaybackEvent } from "./playbackEvents";
import { TraversalDetails, TraversalResult, traversalFrame } from "./TraversalPlayback";
import { occupancy } from "./traversalExplanation";

const actionNames: Record<string, string> = {
  visit: "访问", read: "读取", expand: "展开", descend: "进入子格", prune: "剪枝", select: "选中",
  accept: "保留候选", reject: "排除候选", measure: "测量", emit: "输出", accumulate: "累计体积",
  defer: "留待续查", stop: "停止计算", search: "搜索候选", path: "核对路径",
};
const reasonNames: Record<string, string> = {
  compare_outer_bounds: "比较两个候选格的外包范围", lower_bound_reaches_witness: "剩余候选的下界已达到材料见证上界",
  lower_bound_exceeds_witness: "候选格对无法改进现有上界", moving_cell_empty: "运动侧候选格为空",
  obstacle_cell_empty: "固定侧候选格为空", uncertain_cells_cannot_improve_bound: "这组待定格无法收紧已有的距离界",
  selection_covered: "已遍历选区", outside_slice: "切片范围之外", outside_selection: "选区之外", target_depth: "已到目标深度",
  confirmed_empty_path: "路径全程经过已确认的空格", path_uses_uncertain_cells: "路径经过待核实格",
  contact_budget_reached: "邻接检查达到了预算", no_possible_path: "限定区域内没有连接两端面的路径",
};
interface PageRequest {minimum: number; promise: Promise<EventPage>}

interface Sequence {
  playing: boolean;
  onPlayingChange: (playing: boolean) => void;
  onFinish: (issue?: string) => void;
  /** Keep each visible operation on screen for about one second for recordings. */
  mode?: "normal" | "flash";
}
interface Props {
  call: {id: number; tool: string; status: "ok" | "failed" | "running"; result?: unknown;
    progress?: Record<string, unknown>; progress_event_count?: number; progress_lost_events?: number};
  receipt: VisualizationReceipt;
  onVisualization?: (receipt: VisualizationReceipt) => void | Promise<string | undefined>;
  sequence?: Sequence;
}

function EventDetails({event, action, reason}: {event: PlaybackEvent; action: string; reason?: string}) {
  const targets = Array.isArray(event.targets) ? event.targets.map(fields) : [];
  const locations = targets.map(target => [target.entity_id, target.part_id,
    Number.isInteger(target.depth) && "D" + target.depth, Number.isInteger(target.morton) && "Morton " + target.morton,
    typeof target.state === "string" && (occupancy[target.state] ?? target.state)].filter(Boolean).join(" / ")).filter(Boolean);
  const metrics = [typeof event.lower_bound_m === "number" && (event.distance_unit === "m"
      ? "当前格对外包距离下界 " + dimension(event.lower_bound_m) + " m"
      : "当前格对下界记录值 " + dimension(event.lower_bound_m) + "（旧事件单位未注明）"),
    typeof event.upper_witness_m === "number" && (event.distance_unit === "m"
      ? "当前材料点见证上界 " + dimension(event.upper_witness_m) + " m"
      : "材料点见证记录值 " + dimension(event.upper_witness_m) + "（旧事件单位未注明）"),
    event.upper_witness_m === null && "材料见证上界待定",
    typeof event.pair_tests === "number" && "已检查 " + event.pair_tests.toLocaleString("zh-CN") + " 对",
    typeof event.pending_pairs === "number" && "待处理 " + event.pending_pairs.toLocaleString("zh-CN") + " 对"];
  return <>
    <p aria-label="当前操作"><strong>{action}</strong>{reason && " · " + reason}</p>
    {locations.length > 0 && <small aria-label="当前目标格">{locations.join(" ↔ ")}</small>}
    {metrics.some(Boolean) && <p>{metrics.filter(Boolean).join(" · ")}</p>}
  </>;
}

export default function OperationEventPlayback({call, receipt, onVisualization, sequence}: Props) {
  const [index, setIndex] = useState(0);
  const [page, setPage] = useState<EventPage>();
  const [localPlaying, setLocalPlaying] = useState(false);
  const [pace, setPace] = useState<"sample" | "every">("sample");
  const [speed, setSpeed] = useState(1);
  const [skipped, setSkipped] = useState(0);
  const [error, setError] = useState("");
  const [issue, setIssue] = useState("");
  const [drawn, setDrawn] = useState(-1);
  const [retry, setRetry] = useState(0);
  const panel = useRef<HTMLElement>(null);
  const pages = useRef(new Map<string, EventPage>());
  const requests = useRef(new Map<string, PageRequest>());
  const trace = receipt.operation_trace;
  const running = call.status === "running";
  const published = trace?.event_count ?? call.progress_event_count ?? 0;
  const count = running ? Math.max(published, page?.total ?? 0) : published;
  const playing = sequence?.playing ?? localPlaying;
  const offset = Math.floor(index / pageSize) * pageSize;
  const event = page?.offset === offset ? page.events[index - offset] : undefined;
  const missing = !event && index < count;
  const context = useRef({call, receipt, onVisualization, sequence, count});
  context.current = {call, receipt, onVisualization, sequence, count};
  const sampled = pace === "sample" && count > sampleThreshold;
  const samples = useMemo(() => sampled ? samplePositions(count, trace?.atoms) : undefined, [sampled, count, trace?.atoms]);
  const advance = playbackAdvance(index, count, running, samples);
  const nextRef = useRef(advance);
  nextRef.current = advance;
  const delay = sequence?.mode === "flash" ? 1000 : (sampled ? 1100 : sequence ? 150 : 600) / speed;
  const observedCount = useRef(count);

  useEffect(() => {
    pages.current.clear();
    requests.current.clear();
    setPage(undefined);
    setIndex(0);
    setSkipped(0);
    setError("");
  }, [call.id]);

  useEffect(() => {
    if (!running && count > 0 && index >= count) setIndex(count - 1);
  }, [running, count, index]);

  function setPlaying(next: boolean) {
    const owner = context.current.sequence;
    if (owner) owner.onPlayingChange(next);
    else setLocalPlaying(next);
  }
  function seek(next: number) {setPlaying(false); setSkipped(0); setIndex(next);}

  async function loadPage(pageOffset: number, minimum: number, growing: boolean, force = false): Promise<EventPage> {
    // Include the call id so a late response from a previous call can never enter
    // the cache used by the newly selected operation.
    const key = call.id + ":" + pageOffset;
    const cached = pages.current.get(key);
    const tailMayHaveGrown = growing && !!cached && cached.total < minimum && pageOffset + pageSize > cached.total;
    if (cached && !force && !tailMayHaveGrown) return cached;
    const existing = requests.current.get(key);
    if (existing && (!force || existing.minimum >= minimum)) return existing.promise;
    let request!: Promise<EventPage>;
    request = (async () => {
      const url = "/api/documents/" + encodeURIComponent(documentId) + "/calls/" + call.id + "/events";
      const response = await fetch(url + "?offset=" + pageOffset + "&limit=" + pageSize, {
        signal: AbortSignal.timeout(15000), cache: "no-store",
      });
      if (!response.ok) throw new Error("事件记录读取失败（HTTP " + response.status + "）");
      const batch = readEventPage(await response.json(), pageOffset, minimum, growing);
      if (requests.current.get(key)?.promise === request) pages.current.set(key, batch);
      return batch;
    })();
    requests.current.set(key, {minimum, promise: request});
    try {
      return await request;
    } finally {
      if (requests.current.get(key)?.promise === request) requests.current.delete(key);
    }
  }

  useEffect(() => {
    if (!missing) return;
    let current = true;
    const minimum = context.current.count;
    setError("");
    void loadPage(offset, minimum, running, retry > 0).then(batch => {
      if (current) setPage(batch);
    }).catch(failure => {
      if (current) setError(String(failure));
    });
    return () => {current = false;};
  }, [call.id, missing, offset, running, retry, count]);

  // Keep both the adjacent page and the page containing the next sampled event warm.
  // Sampling can jump across many pages, so adjacent-page prefetch alone still stalls.
  useEffect(() => {
    if (page?.offset !== offset) return;
    for (const targetOffset of playbackPrefetchOffsets(offset, advance, count)) {
      void loadPage(targetOffset, count, running).catch(() => undefined);
    }
  }, [page?.offset, offset, advance, count, running]);

  // A running call can append to the last page while it is being displayed. Refresh that
  // page as soon as the published count grows, instead of waiting for the next step.
  useEffect(() => {
    const grew = count > observedCount.current;
    observedCount.current = count;
    if (!grew || !running || page?.offset !== offset || !page || eventPageCovers(page, count)) return;
    const previousTotal = page.total;
    void loadPage(offset, count, running, true).then(batch => {
      if (batch.total > previousTotal || batch.events.length > page.events.length) setPage(batch);
    }).catch(() => undefined);
  }, [count, running, page?.offset, page?.total, offset]);

  // A completed legacy trace has a shared tree header. Streamed events carry their own targets.
  const hasTrace = !!trace;
  useEffect(() => {
    if (!event) return;
    let current = true;
    const {receipt: saved, onVisualization: show} = context.current;
    const frame = saved.operation_trace ? traversalFrame(saved, saved.operation_trace, event, index, call.id)
      : operationEventVisualization(saved, call.id, event, index);
    const emptyFrame: VisualizationReceipt = {schema_version: 1, snapshot: saved.snapshot, kind: "operation",
      outcome: saved.outcome, targets: [], traversal_event: {call_id: call.id, index, action: event.action, reason: event.reason}};
    async function draw() {
      const problem = saved.snapshot && show ? await show({...frame ?? emptyFrame,
        review_call_id: call.id, review_tool: call.tool}) : undefined;
      if (!current) return;
      if (problem) setIssue(problem);
      // A visualization issue is reported in the panel, but must still resolve
      // this event. Otherwise the playback gate waits forever for drawn === index.
      setDrawn(index);
    }
    setDrawn(-1);
    setIssue("");
    void draw().catch(failure => {
      if (!current) return;
      setIssue(String(failure));
      // Rendering failures should not freeze a continuous recording. The event
      // remains visible in the timeline and playback proceeds to the next one.
      setDrawn(index);
    });
    return () => {current = false;};
  }, [call.id, call.tool, receipt.snapshot?.branch, receipt.snapshot?.step, receipt.snapshot?.world_version, hasTrace, event, index]);

  useEffect(() => {
    if (!playing) return;
    if (!error && (advance === "wait" || (count > 0 && (!event || drawn !== index)))) return;
    const timer = window.setTimeout(() => {
      const next = nextRef.current;
      if (error || next === "finish") {
        const owner = context.current.sequence;
        // A scene can report a per-event visualization issue while the event
        // data remains valid. Keep continuous playback running and expose that
        // issue in the panel. Only a page-read error should stop the sequence.
        if (owner) owner.onFinish(error || undefined);
        else setLocalPlaying(false);
      } else if (typeof next === "number") {
        setSkipped(next - index - 1);
        setIndex(next);
      }
    }, error || !count ? 0 : delay);
    return () => window.clearTimeout(timer);
  }, [playing, advance === "wait", count === 0, drawn, index, event, error, delay]);

  useEffect(() => {
    if (!playing) return;
    const pause = () => {if (document.hidden) setPlaying(false);};
    const navigation = (e: Event) => {
      if (!context.current.sequence && e.target instanceof Node && !panel.current?.contains(e.target)) setPlaying(false);
    };
    document.addEventListener("visibilitychange", pause);
    document.addEventListener("pointerdown", navigation, true);
    document.addEventListener("keydown", navigation, true);
    return () => {
      document.removeEventListener("visibilitychange", pause);
      document.removeEventListener("pointerdown", navigation, true);
      document.removeEventListener("keydown", navigation, true);
    };
  }, [playing]);

  const atom = trace?.atoms?.find(a => a.start <= index && index < a.start + a.count);
  const action = event && (actionNames[event.action] ?? event.action);
  const reason = event?.reason && (reasonNames[event.reason] ?? event.reason);
  return <section ref={panel} className="traversal-player operation-event-player" aria-label={trace ? "递归事件回放" : "操作事件回放"}
    data-event-index={event ? index : undefined} data-event-action={event?.action} data-event-depth={event?.depth}
    data-event-morton={event?.morton}>
    <header><strong>{trace ? "逐格计算过程" : "操作过程事件"}</strong><output>{count ? index + 1 : 0} / {count}</output></header>
    {trace && <p>输入选区 <strong>{trace.entity_id} / {trace.part_id}</strong>{trace.passage &&
      " · 检查局部 " + trace.passage.axis.toUpperCase() + " 轴的两个端面之间是否贯通"}</p>}
    {error ? <p role="alert">{error} <button type="button" onClick={() => setRetry(n => n + 1)}>重试</button></p>
      : event && action ? trace ? <TraversalDetails trace={trace} event={event} index={index} action={action} reason={reason}/>
        : <EventDetails event={event} action={action} reason={reason}/>
      : <p role="status">{count ? "正在读取事件…" : running ? "等待首批事件…" : "本次调用没有记录事件"}</p>}
    {issue && <p role="status">{issue}</p>}
    {(call.progress_lost_events ?? 0) > 0 && <p role="status">
      有 {call.progress_lost_events} 个中间事件未能写入，本回放只包含连续保存的事件。
    </p>}
    {!running && call.progress?.capture_complete === false && !(call.progress_lost_events ?? 0) &&
      <p role="status">这次调用只留下了中断前保存的部分过程。</p>}
    {running && count > 0 && index + 1 >= count && <small role="status">已到当前记录末尾，等待后续计算。</small>}
    {count > 1 && <label className="traversal-atom">播放速度
      <select value={speed} onChange={e => setSpeed(Number(e.currentTarget.value))}>
        <option value={0.5}>0.5×</option><option value={1}>1×</option><option value={2}>2×</option><option value={4}>4×</option>
      </select>
    </label>}
    {count > sampleThreshold && <label className="traversal-atom">长过程播放
      <select value={pace} onChange={e => {setPace(e.currentTarget.value === "sample" ? "sample" : "every"); setSkipped(0);}}>
        <option value="sample">分段抽看</option><option value="every">逐条播放</option>
      </select>
      {samples && <small>抽看 {samples.length} 个位置{skipped > 0 && " · 上次跳过 " + skipped + " 个事件"}</small>}
    </label>}
    {trace?.atoms?.length === 1 && <div className="traversal-atom">原子操作 · {trace.atoms[0].label}</div>}
    {trace?.atoms && trace.atoms.length > 1 && <label className="traversal-atom">原子操作
      <select aria-label="原子操作" value={atom?.start ?? ""} onChange={e => seek(Number(e.currentTarget.value))}>
        {trace.atoms.map(a => <option key={a.start + ":" + a.operation} value={a.start} disabled={!a.count}>
          {a.label}（{a.count} 个事件）</option>)}
      </select>
    </label>}
    {count > 0 && <>
      <input type="range" aria-label={trace ? "事件序号" : "操作事件序号"} min={1} max={count} step={1}
        value={index + 1} onChange={e => seek(Number(e.currentTarget.value) - 1)}/>
      <div className="traversal-buttons">
        <button type="button" aria-label="首个事件" disabled={!index} onClick={() => seek(0)}><ChevronFirst size={16}/></button>
        <button type="button" aria-label="上一个事件" disabled={!index} onClick={() => seek(index - 1)}><ChevronLeft size={16}/></button>
        {!sequence && <button type="button" aria-label={playing ? "暂停事件" : "播放事件"} disabled={!!error || (count === 1 && !running)}
          onClick={() => {
            if (!playing && !running && index === count - 1) {setSkipped(0); setIndex(0);}
            setPlaying(!playing);
          }}>{playing ? <Pause size={14}/> : <Play size={14}/>} {playing ? "暂停" : "播放"}</button>}
        <button type="button" aria-label="下一个事件" disabled={index + 1 >= count}
          onClick={() => seek(index + 1)}><ChevronRight size={16}/></button>
        <button type="button" aria-label="最后一个事件" disabled={index + 1 >= count}
          onClick={() => seek(count - 1)}><ChevronLast size={16}/></button>
      </div>
    </>}
    {trace && <TraversalResult trace={trace} result={call.result}
      stopReason={trace.passage && (reasonNames[trace.passage.stop_reason] ?? trace.passage.stop_reason)}/>}
  </section>;
}

