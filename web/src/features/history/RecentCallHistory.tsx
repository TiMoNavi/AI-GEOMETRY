import { useEffect, useMemo, useState, type ReactNode } from "react";
import { documentId } from "../../api/documents";
import { useLayoutEffect, useRef } from "react";
import type { Summary } from "../../api/session";
import type { VisualizationReceipt } from "../../model/visualization";
import { operationTitle, useToolCatalog } from "../tools/toolCatalog";
import { callNarrative, type JournalCall } from "./callNarrative";
import { callTargetLabel, coordinates, dimension, enrichSpatialCall, fields, type ReportedPartLabels } from "./spatialReview";
import { recordedEdit } from "./runTimeline";
import { buildReplayBatches } from "./replayBatches";
import { observationReads } from "./observationReads";

export interface RecordedCall extends JournalCall {
  trace_id?: string | null;
  call_id?: string;
  args: Record<string, unknown>;
  result: unknown;
  visualization?: VisualizationReceipt;
  after?: {branch: string; head: number; world_version: number; tip?: number};
  activity_kind?: string;
  stages?: {name: string; at?: string; handler?: string}[];
  progress?: Record<string, unknown>;
  progress_event_count?: number;
  event_keyframes?: Record<string, number>;
  progress_lost_events?: number;
}
const families: Record<string, string> = {
  "geometry-measure-cells": "占地与方向支撑", "geometry-measure-cell-clearance": "部件材料间距",
  "geometry-fit-cell-datum": "拟合几何基准", "geometry-measure-cell-datum-angle": "基准夹角",
  "geometry-transform-datum": "基准坐标换算", capture_view: "观察场景", import_model: "导入资产",
};
function background(call: RecordedCall) {
  const sceneRead = call.source === "browser" && call.tool === "model-export-geometry" &&
    (call.source_message === "在工作台查看历史源曲面" || call.source_message?.startsWith("读取当前快照的部件曲面") ||
      /^显示 .* 的源曲面$/.test(call.source_message ?? ""));
  const sessionNavigation = ["history_read", "state_read", "history_undo", "history_redo", "history_switch"].includes(call.tool);
  return call.status === "ok" && (call.activity_kind === "visualization" || sceneRead ||
    (sessionNavigation && !(call.source === "mcp" && call.trace_id)));
}
export function useJournal() {
  const [calls, setCalls] = useState<RecordedCall[]>([]);
  const [error, setError] = useState("");
  const [loaded, setLoaded] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    const known = new Map<number, RecordedCall>();
    let newest = 0, initialized = false, timer = 0;
    const endpoint = "/api/documents/" + encodeURIComponent(documentId) + "/calls?";
    async function read(query: URLSearchParams) {
      const response = await fetch(endpoint + query, {cache: "no-store",
        signal: AbortSignal.any([controller.signal, AbortSignal.timeout(15000)])});
      if (!response.ok) throw new Error("读取步骤记录失败（HTTP " + response.status + "）");
      return await response.json() as {calls: RecordedCall[]; next_after: number | null; next_before: number | null};
    }
    async function refresh() {
      const pending = [...known.values()].filter(call => call.status === "running");
      let changed = false;
      try {
        const query = new URLSearchParams({limit: "64", order: initialized ? "asc" : "desc"});
        if (initialized) query.set("after", String(newest));
        function remember(page: RecordedCall[]) {
          for (const call of page) {
            newest = Math.max(newest, call.id);
            if (background(call)) {
              changed = known.delete(call.id) || changed;
              continue;
            }
            const enriched = enrichSpatialCall(call);
            const previous = known.get(call.id);
            if (!previous || JSON.stringify(previous) !== JSON.stringify(enriched)) {
              known.set(call.id, enriched);
              changed = true;
            }
          }
        }
        do {
          const page = await read(query);
          remember(page.calls);
          const cursor = initialized ? page.next_after : page.next_before;
          if (cursor == null) break;
          query.set(initialized ? "after" : "before", String(cursor));
        } while (!controller.signal.aborted);
        for (const call of pending) remember((await read(new URLSearchParams({id: String(call.id)}))).calls);
        if (controller.signal.aborted) return;
        if (changed || !initialized) setCalls([...known.values()].sort((a, b) => a.id - b.id));
        initialized = true;
        setLoaded(true);
        setError("");
      } catch (reason) {
        if (!controller.signal.aborted) {
          if (changed) setCalls([...known.values()].sort((a, b) => a.id - b.id));
          setError(reason instanceof Error ? reason.message : String(reason));
        }
      }
      if (!controller.signal.aborted) timer = window.setTimeout(refresh, pending.length ? 1200 : 4000);
    }
    void refresh();
    return () => {controller.abort(); window.clearTimeout(timer);};
  }, []);
  return {calls, error, loaded};
}

function describeEdit(call?: RecordedCall) {
  if (!call) return "";
  const a = call.args, target = Array.isArray(a.ids) ? a.ids.filter(id => typeof id === "string").join("、") : "";
  if (call.tool === "geometry-rotate" && coordinates(a.pivot_m) && typeof a.angle_deg === "number") {
    const axis = typeof a.axis === "string" ? a.axis.toUpperCase() : coordinates(a.axis);
    return target + " 绕世界 " + axis + " 轴旋转 " + dimension(a.angle_deg) + "° · 枢轴 " + coordinates(a.pivot_m) + " m";
  }
  if (call.tool === "translate" && coordinates(a.delta))
    return target + " 平移 " + coordinates(a.delta) + (typeof a.unit === "string" ? " " + a.unit : "");
  if (call.tool === "instantiate_geometry_asset" && typeof a.entity_id === "string")
    return "创建实例 " + a.entity_id + (coordinates(a.translation_m) ? " · 初始平移 " + coordinates(a.translation_m) + " m" : "");
  return "";
}

function StepCalls({calls, heading, onOpenCall, labels, selected}: {calls: RecordedCall[]; heading?: string;
  labels: ReportedPartLabels; selected?: number; onOpenCall: (id: string, playGroup?: boolean) => void}) {
  const {tools} = useToolCatalog();
  const batches = useMemo(() => buildReplayBatches(calls.map(call => ({
    branch: call.visualization?.snapshot?.branch ?? "", step: call.visualization?.snapshot?.step ?? -1, call,
  })), tools), [calls, tools]);
  const reads = useMemo(() => observationReads(calls), [calls]);
  const groups: {key: string; title?: string; members: RecordedCall[]}[] = [];
  for (const call of calls) {
    const read = reads.get(call.id);
    const page = call.visualization?.asset_geometry?.page;
    const limit = call.args.face_limit;
    const title = read && (page ? "读取分量源面" + (typeof limit === "number" ? `（每页最多 ${limit} 面）` : "") : read.title);
    const key = JSON.stringify([call.trace_id, call.source, call.tool, read?.group, title]);
    const previous = groups.at(-1);
    if (previous?.key === key) previous.members.push(call);
    else groups.push({key, title, members: [call]});
  }
  return <div className="step-observations">
    {calls.length > 0 && heading && <small className="step-observation-heading">{heading}</small>}
    {groups.map(group => {
      const {members} = group;
      const tool = members[0].tool;
      const batch = batches.get(calls.indexOf(members[0]));
      const wholeGroup = batch && batch.rows.length === members.length;
      const footprint = tool === "geometry-measure-cells" && members.some(c => /占地|方向支撑/.test(c.source_message ?? ""));
      const title = group.title ?? (tool === "geometry-measure-cells" && !footprint ? "测量格选区" :
        families[tool] ?? operationTitle(tools, tool, members[0].title));
      const conclusions = new Set(members.map(c => c.visualization?.result_summary));
      const onlyLower = tool === "geometry-measure-cell-clearance" && members.every(c => {
        const bounds = fields(c.result).distance_interval_m;
        return Array.isArray(bounds) && typeof bounds[0] === "number" && bounds[1] === null;
      });
      const missingCenter = footprint && members.every(c => fields(fields(c.result).projection).bounds_center_uv_interval_m === null);
      const traceCount = members.reduce((total, c) => total + (c.visualization?.operation_trace?.event_count ?? c.progress_event_count ?? 0), 0);
      const repeats = members.filter(c => reads.get(c.id)?.title === "复读分量面页").length;
      const common = repeats ? `${repeats} 次返回已读面页范围` : traceCount ? traceCount.toLocaleString("zh-CN") + " 个过程事件" :
        conclusions.size === 1 ? members[0].visualization?.result_summary :
        onlyLower ? "各组均取得下界，上界未定" : missingCenter ? "各部件的投影中心均未决" : "";
      const failures = members.filter(c => c.status === "failed").length;
      return <details key={members[0].id} data-observation={tool} open={members.some(c => c.id === selected) || undefined}><summary>
        <span>{title}</span><small>{members.length} 次</small>
        {failures > 0 ? <em>{failures} 次失败</em> : !wholeGroup && common && <em>{common}</em>}
      </summary>{wholeGroup && <div className="step-batch-summary">
        <p>{batch.summary}</p>
        <button type="button" onClick={() => onOpenCall(String(members[0].id), true)}>从这组检查开始回放</button>
      </div>}{members.map(call => {
        const narrative = callNarrative(call, title);
        const subject = callTargetLabel(call, labels);
        const pitch = call.args.voxel_size_m;
        const label = tool === "import_model" && typeof pitch === "number" ? "格宽 " + dimension(pitch * 1000) + " mm" :
          subject && ["geometry-measure-cells", "geometry-measure-cell-clearance", "geometry-fit-cell-datum",
            "geometry-measure-cell-datum-angle"].includes(tool) ? subject : narrative.action;
        const trace = call.visualization?.operation_trace;
        const read = reads.get(call.id);
        return <button key={call.id} type="button" data-call-id={call.id} aria-current={call.id === selected || undefined}
          onClick={() => onOpenCall(String(call.id))}
          title={narrative.action + " · 回放操作 #" + call.id}>
          <span>{read?.detail ?? label}</span><small>{read ? narrative.action : trace ? trace.atoms?.map(a => a.label + " " + a.count).join(" → ") ||
            trace.event_count + " 个逐格事件" : call.status === "running" ? "进行中" : narrative.conclusion || "查看回执"}</small>
        </button>;
      })}</details>;
    })}
  </div>;
}

export function stepHistory(calls: RecordedCall[], branch: string, steps: Summary[]) {
  const edits = new Map(calls.filter(c => recordedEdit(c) && !c.stages?.some(stage => stage.name === "receipt"))
    .map(c => [c.call_id, c]));
  const bySnapshot = new Map<string, RecordedCall[]>();
  for (const c of calls) {
    const snap = c.visualization?.snapshot;
    if (recordedEdit(c) || !snap) continue;
    const key = JSON.stringify([snap.branch, snap.step]);
    const list = bySnapshot.get(key);
    if (list) list.push(c); else bySnapshot.set(key, [c]);
  }
  const at = (name: string, step: number) => bySnapshot.get(JSON.stringify([name, step])) ?? [];
  const row = (step: number, commit?: RecordedCall) => {
    const origin = commit?.after?.branch ?? branch;
    return {step, commit, origin, inherited: origin === branch ? [] : at(origin, step), calls: at(branch, step)};
  };
  const initial = row(0, edits.get(steps[0]?.call_id));
  return {initial, rows: steps.map(s => row(s.step, edits.get(s.call_id)))};
}

export default function RecentCallHistory({branch, steps, showPreparation, renderStep, onOpenCall, onReceipt, onOpenLog, journal, labels, selected, follow, editStep}: {
  branch: string; steps: Summary[]; showPreparation: boolean;
  journal: ReturnType<typeof useJournal>; labels: ReportedPartLabels; selected?: number;
  follow: boolean; editStep?: number;
  renderStep: (s: Summary, editDetail: string) => ReactNode; onOpenCall: (id: string, playGroup?: boolean) => void;
  onReceipt: (id: string) => void; onOpenLog: () => void;
}) {
  const {initial, rows} = useMemo(() => stepHistory(journal.calls, branch, steps), [journal.calls, branch, steps]);
  const list = useRef<HTMLOListElement>(null);
  useLayoutEffect(() => {
    const panel = list.current?.closest<HTMLElement>(".history-main-content");
    if (!follow || !panel?.clientHeight || (selected === undefined && editStep === undefined)) return;
    const row = list.current?.querySelector<HTMLElement>(editStep !== undefined
      ? '[data-history-step="' + editStep + '"] > .history-row' : 'button[data-call-id="' + selected + '"]');
    if (!row?.getClientRects().length) return;
    const bounds = panel.getBoundingClientRect(), target = row.getBoundingClientRect();
    if (target.top < bounds.top || target.height > panel.clientHeight) {
      panel.scrollTop += target.top - bounds.top - 6;
    } else if (target.bottom > bounds.bottom) {
      panel.scrollTop += target.bottom - bounds.bottom + 6;
    }
  }, [follow, selected, editStep, rows]);
  const props = {onOpenCall, labels, selected};
  const error = journal.error;
  return <>
    {error && <p className="recent-call-error" role="status">{error}</p>}
    <ol className="history-list" ref={list}>
      {showPreparation && (initial.inherited.length > 0 || initial.calls.length > 0) && <li data-history-step="0"><strong className="step-preparation">初始快照</strong>
        <StepCalls calls={initial.inherited} heading={`共同起点 · ${initial.origin} 快照的检查与证据`} {...props}/>
        <StepCalls calls={initial.calls} heading={`当前分支 · ${branch} 的检查与证据`} {...props}/></li>}
      {steps.map((s, i) => {
        const {commit, origin, inherited, calls} = rows[i];
        return <li key={s.step} data-history-step={s.step}>
          {renderStep(s, describeEdit(commit))}
          {commit && commit.tool === "geometry-rotate" && commit.visualization?.evidence?.points?.length ?
            <button className="history-pivot-link" onClick={() => onReceipt(String(commit.id))}>在场景中查看旋转枢轴</button> : null}
          <StepCalls calls={inherited} heading={`源分支 · ${origin} 第 ${s.step} 步的既有检查`} {...props}/>
          <StepCalls calls={calls} heading={`当前分支 · ${branch} 第 ${s.step} 步的检查与证据`} {...props}/>
        </li>;
      })}
    </ol>
    <button className="history-journal-link" onClick={onOpenLog}>查看完整调用日志</button>
  </>;
}
