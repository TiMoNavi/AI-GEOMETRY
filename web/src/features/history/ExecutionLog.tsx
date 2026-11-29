import { useEffect, useRef, useState } from "react";
import { Activity, ChevronLeft, ChevronRight, ListTree, Play } from "lucide-react";
import { Badge, type BadgeTone } from "../../components/ui/badge-clean";
import { CodeBlock } from "../../components/ui/code-block-clean";
import { useAgentSession, type AgentTurn } from "../agent/agentSession";
import { documentId } from "../../api/documents";
import { operationTitle, operationTitles, useToolCatalog } from "../tools/toolCatalog";
import { LeafSurfaceButton } from "../viewport/LeafSurfaceView";
import { callTool } from "../../api/session";
import type { VisualizationReceipt } from "../../model/visualization";
import OperationEventPlayback from "./OperationEventPlayback";
import DecisionDetails from "./DecisionDetails";
import SelectionSources from "./SelectionSources";
import type { RecordedCall } from "./RecentCallHistory";
import { enrichSpatialCall } from "./spatialReview";
import "./executionLog.css";

export interface ExecutionPosition {
  branch: string;
  head: number;
  tip: number;
  revision: number;
  world_version: number;
}

interface Execution {
  id: number;
  tool: string;
  title?: string;
  search_method?: "octree" | "direct" | "mixed" | null;
  source: "mcp" | "browser" | "http";
  status: "ok" | "failed" | "running";
  started_at: string;
  finished_at: string | null;
  duration_ms: number | null;
  trace_id: string | null;
  call_id: string | null;
  client_id?: string | null;
  source_message: string | null;
  before: ExecutionPosition | null;
  after: ExecutionPosition | null;
  args: unknown;
  request?: Record<string, unknown>;
  result: unknown;
  visualization?: VisualizationReceipt;
  progress?: Record<string, unknown>;
  progress_event_count?: number;
  event_keyframes?: Record<string, number>;
  progress_lost_events?: number;
  error: string | null;
  error_code: string | null;
  stages: { name: string; at: string; handler?: string }[];
}

interface LogPage {
  calls: Execution[];
  next_after: number | null;
  next_before: number | null;
}

interface LogPageCursor {
  cursor?: number;
  previous: LogPageCursor | null;
}

const timeFormatter = new Intl.DateTimeFormat("zh-CN", {
  hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
});
const sources = { mcp: "MCP", browser: "网页", http: "HTTP" };
const statuses = { running: "运行中", ok: "成功", failed: "失败" };
const statusTones = { running: "info", ok: "success", failed: "danger" } satisfies Record<Execution["status"], BadgeTone>;
const methodLabels = { direct: "直接计算", octree: "八叉树", mixed: "混合计算" };
const stages: Record<string, string> = {
  received: "收到请求", session: "进入会话", dispatch: "分派工具",
  compute: "执行计算", receipt: "复用回执", committed: "提交事务", reply: "返回结果",
  failed: "执行失败", interrupted: "执行中断",
};
const turnStatuses: Record<AgentTurn["status"], string> = {
  running: "运行中", completed: "解题执行已结束", failed: "执行失败", cancelled: "已取消", interrupted: "执行中断",
};

function elapsedLabel(milliseconds: number) {
  return milliseconds < 1000 ? `${Math.round(milliseconds)} ms` : `${(milliseconds / 1000).toFixed(2)} 秒`;
}

function TurnSummary({ turn }: { turn: AgentTurn | null }) {
  if (!turn) return null;
  const elapsed = turn.duration_ms ?? (turn.status === "running"
    ? Math.max(0, Date.now() - turn.started_at * 1000) : null);
  const usage = turn.token_usage;
  const totalTokens = usage?.total_tokens ??
    ((usage?.input_tokens ?? 0) + (usage?.output_tokens ?? 0));
  return <section className="execution-turn-summary" data-status={turn.status} aria-label="AI 本轮用量">
    <div><strong>AI 本轮</strong><span>{turnStatuses[turn.status]}</span>
      {elapsed !== null && <span>{elapsedLabel(elapsed)}</span>}</div>
    {turn.model && <small>{turn.model}</small>}
    {usage ? <div className="execution-token-usage">
      <strong>{totalTokens.toLocaleString("zh-CN")} tokens</strong>
      <span>输入 {(usage.input_tokens ?? 0).toLocaleString("zh-CN")}</span>
      <span>缓存 {(usage.cached_input_tokens ?? 0).toLocaleString("zh-CN")}</span>
      <span>输出 {(usage.output_tokens ?? 0).toLocaleString("zh-CN")}</span>
      {usage.reasoning_output_tokens != null && <span>推理 {usage.reasoning_output_tokens.toLocaleString("zh-CN")}</span>}
      {usage.source && <small>用量按模型请求逐次累计</small>}
    </div> : <small>{turn.status === "running" ? "等待模型用量" : "未收到模型 token 用量"}</small>}
  </section>;
}

function executionIntent(call: Execution): string | null {
  const saved = call.source_message?.trim().replace(/\s+/g, " ");
  if (saved) return saved.length > 100 ? `${saved.slice(0, 99)}…` : saved;
  const args = call.args && typeof call.args === "object" && !Array.isArray(call.args)
    ? call.args as Record<string, unknown> : {};
  const target = [args.entity_id, args.part_id].filter((value): value is string => typeof value === "string");
  const scope = target.join(" / ");
  if (call.tool === "geometry-observe-cells" || call.tool === "geometry-read-cell-surface") {
    const address = [args.depth, args.morton].every(value => typeof value === "number")
      ? `D${args.depth} · Morton ${args.morton}` : "根格";
    return [operationTitles[call.tool], scope, address].filter(Boolean).join(" · ");
  }
  if (call.tool === "geometry-refine-region") {
    const width = typeof args.target_cell_size_m === "number" ? `至 ${Number(args.target_cell_size_m.toPrecision(5))} m` : "";
    return [operationTitles[call.tool], scope, width].filter(Boolean).join(" · ");
  }
  if (call.tool === "instantiate_geometry_asset") {
    const entity = typeof args.entity_id === "string" ? `作为 ${args.entity_id}` : "";
    return [operationTitles[call.tool], entity].filter(Boolean).join(" · ");
  }
  if (call.tool === "import_model") {
    return typeof args.source_path === "string" ? `导入 ${args.source_path}` : operationTitles[call.tool];
  }
  return operationTitles[call.tool] ?? (scope ? `目标 ${scope}` : null);
}

async function readLog(query: URLSearchParams, signal: AbortSignal): Promise<LogPage> {
  const response = await fetch("/api/documents/" + encodeURIComponent(documentId) + "/calls?" + query, {
    signal: AbortSignal.any([signal, AbortSignal.timeout(8000)]), cache: "no-store",
  });
  if (!response.ok) throw new Error("读取调用日志失败（HTTP " + response.status + "）");
  const page: LogPage = await response.json();
  return {...page, calls: page.calls.map(enrichSpatialCall)};
}

const measurementFields: [string, string, string?][] = [
  ["angle_deg", "较小平面夹角", "°"],
  ["accepted_count", "匹配候选数"],
  ["permutations_tested", "已检验对应"], ["search_complete", "匹配搜索已完成"],
  ["solid_relation", "实体关系"], ["boundary_relation", "边界交集"], ["interiors_overlap", "内部重叠"],
  ["relation", "几何关系"], ["distance_interval_m", "距离区间", "m"],
  ["penetration", "路径实体穿入"], ["end_support_contact", "终点支撑接触"],
  ["first_boundary_contact_t_exact", "首次边界接触 t"], ["first_contact_deg", "首次接触角", "°"],
  ["contact_intervals_deg", "接触角区间"], ["overlap_intervals_deg", "穿入角区间"],
  ["unresolved_intervals_deg", "未决角区间"],
  ["contained", "投影包含"], ["outside_area_m2", "越界面积", "m²"],
  ["projected_area_m2", "投影并集面积", "m²"], ["domain_area_m2", "测量区域面积", "m²"],
  ["uncovered_area_m2", "未覆盖面积", "m²"], ["surface_area_m2", "表面积", "m²"],
  ["volume_m3", "材料体积", "m³"], ["lower_bound_m3", "体积下界", "m³"], ["upper_bound_m3", "体积上界", "m³"],
  ["section_area_m2", "截面面积", "m²"], ["offset_m", "沿法向偏移", "m"],
  ["target_area_m2", "目标截面面积", "m²"], ["area_residual_m2", "面积残差", "m²"],
];
const evidenceFields: [string, string][] = [
  ["part_a_id", "部件 A"], ["part_b_id", "部件 B"], ["part_id", "部件"],
  ["depth", "格深度"], ["morton", "Morton"], ["returned_patch_count", "当前页裁剪面片数"],
  ["candidate_count", "候选面数"], ["interval_m", "距离区间（米）"],
  ["complete", "查询范围已查完"], ["visited_pairs", "访问节点对"], ["candidate_pairs_checked", "检查叶面候选对"],
  ["patch_coverage", "面片覆盖"], ["selected_source_triangle_count", "所选源面数"],
  ["geometry_basis", "几何依据"], ["solid_reason", "实体判定依据"], ["section_coverage_basis", "截面覆盖依据"],
  ["source_triangle_count", "源三角面数"], ["triangles_tested", "检测三角面数"],
  ["triangle_pairs_tested", "检测三角面对数"], ["visited_nodes", "访问节点数"], ["stop_reason", "停止原因"],
];
const verdicts: Record<string, string> = {
  disjoint: "分离", separated: "分离", touching: "接触", point: "点", line: "线", area: "面",
  overlap: "重叠", equal: "重合", a_within_b: "A 在 B 内", b_within_a: "B 在 A 内", undetermined: "未确定",
};

function GeometryResult({ result }: { result: unknown }) {
  if (!result || typeof result !== "object" || Array.isArray(result)) return null;
  const top = result as Record<string, unknown>;
  // An inverse section query stores the final measured plane alongside its search status.
  const section = top.section && typeof top.section === "object" ? top.section : {};
  const address = top.address && typeof top.address === "object" ? top.address : {};
  const evidenceData = top.evidence && typeof top.evidence === "object" ? top.evidence : {};
  const fields: Record<string, unknown> = { ...section, ...address, ...evidenceData, ...top };
  function rows(definitions: [string, string, string?][]) {
    return definitions.flatMap(([key, label, unit]) => {
      if (!(key in fields)) return [];
      const value = fields[key];
      if (value === null && (key === "domain_area_m2" || key === "uncovered_area_m2")) return [];
      let display: string;
      if (value === null) display = "未确定";
      else if (Array.isArray(value) && value.every(v => v === null || typeof v === "number"))
        display = "[" + value.map(v => v ?? "未确定").join(", ") + "]";
      else if (Array.isArray(value) && value.every(v => v && typeof v === "object" && !Array.isArray(v))) {
        const ranges = value.flatMap(item => {
          const range = item as Record<string, unknown>;
          return typeof range.start_deg === "number" && typeof range.end_deg === "number"
            ? [`${range.start_deg}°–${range.end_deg}°`] : [];
        });
        display = ranges.length ? ranges.slice(0, 5).join(", ") : "无";
      }
      else if (typeof value === "boolean") display = value ? "是" : "否";
      else if (typeof value === "string") display = verdicts[value] ?? value;
      else if (typeof value === "number") display = String(value);
      else return [];
      return [<div key={key}><dt>{label}</dt><dd>{display}{unit && value !== null && " " + unit}</dd></div>];
    });
  }
  const measurements = rows(measurementFields);
  const evidence = rows(evidenceFields);
  if (!measurements.length && !evidence.length) return null;
  return <dl aria-label="几何结果">{measurements}{evidence}</dl>;
}

interface PlaneFace { entity_id: string; part_id: string; depth: number; morton: number; face_id: number }
interface PlaneResult { angle_deg: number; surface_a: PlaneFace & {normal_world?: number[]};
  surface_b: PlaneFace & {normal_world?: number[]} }

function PlaneWitnesses({ call, branch, step }: {call: Execution; branch: string; step: number}) {
  const saved = call.result as PlaneResult;
  const args = call.args as {surface_a: PlaneFace; surface_b: PlaneFace};
  const [checked, setChecked] = useState<PlaneResult>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function measure() {
    setBusy(true); setError("");
    try {
      const result = await callTool<PlaneResult>("geometry-measure-plane-angle", {branch, step,
        surface_a: args.surface_a, surface_b: args.surface_b}, {source_message: "在原快照复测两片叶格裁剪面的夹角"});
      setChecked(result.result);
    } catch (e) { setError(String(e)); }
    finally { setBusy(false); }
  }
  return <div className="plane-witnesses">
    {(["surface_a", "surface_b"] as const).map((key, i) => {
      const face = args[key];
      if (!face || typeof face.face_id !== "number") return null;
      const normal = (checked ?? saved)[key]?.normal_world;
      return <section key={key} aria-label={`面片 ${i + 1}`}>
        <strong>{face.entity_id} / {face.part_id} · 源面 #{face.face_id}</strong>
        <p>第 {face.depth} 层 · Morton {face.morton}
          {Array.isArray(normal) && normal.length === 3 && normal.every(n => typeof n === "number")
            && ` · 世界法向 (${normal.map(v => Number(v.toPrecision(7))).join(", ")})`}</p>
        <LeafSurfaceButton branch={branch} step={step} entityId={face.entity_id} partId={face.part_id}
          depth={face.depth} morton={face.morton} faceId={face.face_id}/>
      </section>;
    })}
    <button className="log-link" disabled={busy} onClick={() => void measure()}>{busy ? "正在复测…" : "在此快照复测夹角"}</button>
    {checked && <output>复测 {Number(checked.angle_deg.toPrecision(9))}°</output>}
    {error && <p role="alert">{error}</p>}
  </div>;
}

function JsonDetails({ label, value }: { label: string; value: unknown }) {
  const [open, setOpen] = useState(false);
  return <details className="log-json" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>{label}</summary>
    {open && <CodeBlock language="json" code={JSON.stringify(value, null, 2) ?? ""} maxHeight={210}/>}
  </details>;
}

function ExecutionDetails({ call, journal, onPosition, onChain, onVisualization, showTraversal }: {
  call: Execution; onPosition?: (p: ExecutionPosition) => void; onChain?: (id: string) => void;
  journal?: RecordedCall[];
  onVisualization?: Props["onVisualization"];
  showTraversal: boolean;
}) {
  const { tools } = useToolCatalog();
  const leaf = recordedLeaf(call);
  const result = call.result as {branch?: string; step?: number; world_version?: number} | null;
  const measured = result && typeof result.branch === "string" && typeof result.step === "number"
    ? {branch: result.branch, step: result.step} : null;
  const cursor = call.after ?? call.before;
  const reviewAt = reviewPosition(call);
  const visualization = call.visualization;
  const [traceCall, setTraceCall] = useState<number | null>(null);
  const hasEvents = showTraversal && !!visualization?.snapshot &&
    (!!visualization.operation_trace || (call.progress_event_count ?? 0) > 0);
  const choosing = !!visualization?.decision && traceCall !== call.id;
  const canVisualize = !!visualization && (!!visualization.targets.length || !!visualization.cells?.length ||
    !!visualization.motion || !!visualization.evidence || !!visualization.asset_geometry || !!visualization.region_m);
  const turn = call.tool === "geometry-rotate" && call.args && typeof call.args === "object"
    ? call.args as { angle_deg?: number; pivot_m?: number[]; axis?: string | number[] } : null;
  return <section aria-label="执行详情" className="execution-detail" data-tool={call.tool} data-status={call.status}>
    <h3><Activity size={14}/>执行详情</h3>
    <strong className="execution-name">{operationTitle(tools, call.tool, call.title)}</strong>
    <a className="log-link" href={"/project/" + encodeURIComponent(documentId) + "/?call=" + call.id}>
      调用记录 #{call.id} 的链接</a>
    {journal && <SelectionSources calls={journal} trace={call.trace_id} id={call.id}/>}
    {visualization?.result_summary && <p className="review-result">{visualization.result_summary}</p>}
    {visualization?.evidence_summary && <p className="review-evidence">{visualization.evidence_summary}</p>}
    {hasEvents && visualization?.decision && <button type="button" className="log-link"
      onClick={() => {
        setTraceCall(choosing ? call.id : null);
        if (!choosing) void onVisualization?.({...visualization, review_call_id: call.id, review_tool: call.tool});
      }}>{choosing ? "查看选择前的计算过程" : "返回选择结果"}</button>}
    {choosing && visualization && <DecisionDetails key={`decision-${call.id}`} receipt={visualization}
      onInspect={showTraversal && onVisualization ? frame => void onVisualization({...frame,
        review_call_id: call.id, review_tool: call.tool}) : undefined}/>}
    {hasEvents && !choosing && visualization &&
      <OperationEventPlayback key={`events-${call.id}`} call={call}
        receipt={{...visualization, review_call_id: call.id, review_tool: call.tool}}
        onVisualization={onVisualization}/>}
    {canVisualize && !visualization?.operation_trace && reviewAt && onVisualization && <button type="button" className="log-link"
      onClick={() => void onVisualization({...visualization!, review_call_id: call.id, review_tool: call.tool})}>
      {visualization?.translation_path ? "查看平移路径" : visualization?.kind === "rotation_sweep" ? "显示碰撞过程" :
        visualization?.kind.startsWith("octree_") ? "显示递归与格层级" : "显示几何证据"}</button>}
    {call.tool === "motion-check-rotation" && call.status === "ok" &&
      <a className="log-link" href={"?rotation_call=" + call.id}>在三维场景回放转动</a>}
    <GeometryResult result={call.result}/>
    {turn && typeof turn.angle_deg === "number" && Array.isArray(turn.pivot_m) && <dl aria-label="旋转参数">
      <div><dt>世界枢轴点</dt><dd>({turn.pivot_m.join(", ")}) m</dd></div>
      <div><dt>世界轴方向</dt><dd>{Array.isArray(turn.axis) ? turn.axis.join(", ") : turn.axis?.toUpperCase()}</dd></div>
      <div><dt>旋转角</dt><dd>{turn.angle_deg}°</dd></div>
    </dl>}
    {measured && <div>测量快照 {onPosition && cursor ?
      <button className="log-link" onClick={() => onPosition({...cursor, branch: measured.branch,
        head: measured.step, tip: measured.branch === cursor.branch ? Math.max(cursor.tip, measured.step) : measured.step})}>
        {measured.branch} · 第 {measured.step} 步</button> : `${measured.branch} · 第 ${measured.step} 步`}
      {typeof result?.world_version === "number" && ` · 世界 v${result.world_version}`}</div>}
    {measured && call.tool === "geometry-measure-plane-angle" && call.status === "ok" &&
      <PlaneWitnesses key={call.id} call={call} {...measured}/>}
    {leaf && <LeafSurfaceButton {...leaf}/>}
    <dl>
      <div><dt>来源</dt><dd>{sources[call.source]}</dd></div>
      <div><dt>状态</dt><dd>{statuses[call.status]}</dd></div>
      {call.search_method && <div><dt>本次计算方式</dt><dd>{methodLabels[call.search_method]}</dd></div>}
      <div><dt>开始时间</dt><dd>{new Date(call.started_at).toLocaleString("zh-CN", {hour12: false})}</dd></div>
      {call.duration_ms != null && <div><dt>耗时</dt><dd>{call.duration_ms} ms</dd></div>}
      {[["调用 ID", call.call_id], ["客户端 ID", call.client_id], ["链路 ID", call.trace_id]].map(([label, value]) =>
        value && <div key={label}><dt>{label}</dt><dd><code>{value}</code></dd></div>)}
    </dl>
    {call.trace_id && onChain && <button className="log-link" onClick={() => onChain(call.trace_id!)}>查看同一链路</button>}
    {call.source_message && <p className="trace-message">{call.source_message}</p>}
    <ol aria-label="执行阶段" className="trace-stages">
      {call.stages.map((stage, index) => <li key={index} data-stage={stage.name}>
        <span>{stages[stage.name] ?? stage.name}{stage.handler && <code>{stage.handler}</code>}</span>
        <time dateTime={stage.at} title={stage.at}>+{Date.parse(stage.at) - Date.parse(call.started_at)} ms</time>
      </li>)}
    </ol>
    <dl className="log-positions">
      {(["before", "after"] as const).map(side => {
        const position = call[side];
        return position && <div key={side}>
          <dt>{side === "before" ? "执行前" : "执行后"}</dt>
          <dd>{onPosition ? <button type="button" className="log-link" onClick={() => onPosition(position)}>
            {position.branch} · 第 {position.head} 步</button> : <span>{position.branch} · 第 {position.head} 步</span>}
            <small>修订 {position.revision} · 世界 v{position.world_version}</small></dd>
        </div>;
      })}
    </dl>
    <JsonDetails label="输入参数" value={call.args}/>
    {call.request && Object.keys(call.request).length > 0 &&
      <JsonDetails label="请求上下文" value={call.request}/>}
    {call.result != null && <JsonDetails label="结果摘要" value={call.result}/>}
    {call.error && <p className="trace-error">{call.error_code && <code>{call.error_code} · </code>}{call.error}</p>}
  </section>;
}

function recordedLeaf(call: Execution) {
  if (call.tool !== "geometry-read-cell-surface" || call.status !== "ok") return null;
  const args = call.args as Record<string, unknown> | null;
  const result = call.result as Record<string, unknown> | null;
  const address = result?.address as Record<string, unknown> | undefined;
  if (!args || args.omitted_fields || !result || !address) return null;
  const { entity_id: entityId, part_id: partId, depth, morton } = args;
  const { branch, step } = result;
  const stringId = (value: unknown): value is string =>
    typeof value === "string" && value.length > 0 && !(value.length >= 385 && value.endsWith("…"));
  const index = (value: unknown): value is number =>
    typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
  if (!stringId(entityId) || !stringId(partId) || !stringId(branch) || !index(step) ||
      !index(depth) || !index(morton) || result.entity_id !== entityId || address.part_id !== partId ||
      address.depth !== depth || address.morton !== morton ||
      (args.branch !== undefined && args.branch !== branch) || (args.step !== undefined && args.step !== step))
    return null;
  return { entityId, partId, depth, morton, branch, step };
}

interface Props {
  journal?: RecordedCall[];
  onPlayTrace?: (trace: string) => void;
  externalPlayback?: boolean;
  visible: boolean;
  onPosition?: (position: ExecutionPosition) => void;
  onLinkedSnapshot?: (position: { branch: string; step: number; tip: number }) => void;
  onVisualization?: (visualization: VisualizationReceipt) => void | Promise<string | undefined>;
}

function reviewPosition(call: Execution): ExecutionPosition | null {
  const cursor = call.after ?? call.before;
  const snapshot = call.visualization?.snapshot;
  if (!cursor && !snapshot) return null;
  if (!snapshot) return cursor;
  const base = cursor ?? {branch: snapshot.branch, head: snapshot.step, tip: snapshot.step,
    revision: 0, world_version: snapshot.world_version ?? 0};
  return {...base, branch: snapshot.branch, head: snapshot.step,
    tip: snapshot.branch === base.branch ? Math.max(base.tip, snapshot.step) : snapshot.step,
    world_version: snapshot.world_version ?? base.world_version};
}

function CallPage({ trace, linkedId, onTrace, visible, onPosition, onLinkedSnapshot, onVisualization, onPlayTrace, externalPlayback, journal }: Props & {
  trace: string | null; linkedId: string | null; onTrace: (id: string | null) => void;
}) {
  const { tools } = useToolCatalog();
  const [navigation, setNavigation] = useState<LogPageCursor>({ previous: null });
  const cursor = navigation.cursor;
  const [page, setPage] = useState<LogPage | null>(null);
  const [selected, setSelected] = useState<Execution | null>(null);
  const {state: agentSession} = useAgentSession();
  const [error, setError] = useState("");
  const runningId = selected?.status === "running" ? selected.id : null;
  const linked = linkedId === null ? null : page?.calls[0];
  const turnTraceId = trace ?? linked?.trace_id;
  const agentTurn = turnTraceId ? agentSession?.turns?.find(turn => turn.trace_id === turnTraceId) ?? null : null;
  const previewed = useRef<number | null>(null);
  useEffect(() => {
    if (externalPlayback || !linked || linked.status === "running" || !onLinkedSnapshot || previewed.current === linked.id) return;
    const cursor = linked.after ?? linked.before;
    if (!cursor) return;
    const position = reviewPosition(linked);
    if (!position) return;
    previewed.current = linked.id;
    if (linked.visualization && onVisualization) void onVisualization({...linked.visualization,
      review_call_id: linked.id, review_tool: linked.tool});
    else onLinkedSnapshot({ branch: position.branch, step: position.head, tip: position.tip });
  }, [linked, onLinkedSnapshot, onVisualization, externalPlayback]);
  useEffect(() => {
    if (!visible) return;
    const controller = new AbortController();
    const params = new URLSearchParams({ limit: trace ? "100" : "20" });
    if (linkedId !== null) {
      if (!/^[1-9]\d*$/.test(linkedId) || !Number.isSafeInteger(Number(linkedId))) {
        setError("调用记录编号无效。");
        return;
      }
      params.set("id", linkedId);
    }
    if (trace) { params.set("trace_id", trace); params.set("order", "asc"); }
    if (cursor !== undefined) params.set(trace ? "after" : "before", String(cursor));
    let timer: number;
    async function refresh() {
      let poll = true;
      try {
        if (document.hidden) return;
        const next = await readLog(params, controller.signal);
        if (linkedId !== null) poll = next.calls[0]?.status === "running";
        // Calls that started earlier can leave the current page while they are still running.
        let detached: Execution | undefined;
        if (runningId !== null && !next.calls.some(call => call.id === runningId)) {
          const exact = await readLog(new URLSearchParams({ id: String(runningId) }), controller.signal);
          detached = exact.calls[0];
        }
        if (controller.signal.aborted) return;
        setPage(next);
        setSelected(current => current && (next.calls.find(call => call.id === current.id)
          ?? (detached?.id === current.id ? detached : current)));
        setError("");
      } catch (reason) {
        if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : String(reason));
      } finally {
        if (poll && !controller.signal.aborted) timer = window.setTimeout(refresh, 1200);
      }
    }
    void refresh();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [cursor, trace, linkedId, visible, runningId]);

  function inspect(call: Execution) {
    if (selected?.id === call.id) { setSelected(null); return; }
    setSelected(call);
    if (call.status !== "running") {
      if (call.visualization && onVisualization) void onVisualization({...call.visualization,
        review_call_id: call.id, review_tool: call.tool});
      else {
        const position = reviewPosition(call);
        if (position) onPosition?.(position);
      }
    }
  }

  function movePage(next: LogPageCursor) {
    setPage(null);
    setSelected(null);
    setNavigation(next);
  }
  const next = trace ? page?.next_after : page?.next_before;
  if (linkedId !== null) return <section aria-label="执行日志" className="execution-log">
    <div className="log-heading"><h3><ListTree size={15}/>执行日志</h3>
      <button className="log-link" onClick={() => onTrace(null)}>全部调用</button></div>
    {agentTurn && linked && <TurnSummary turn={agentTurn}/>}
    {error ? <p className="trace-error" role="alert">{error}</p>
      : linked ? <ExecutionDetails call={linked} journal={journal} onPosition={onPosition} onChain={onTrace} showTraversal={visible && !externalPlayback}
        onVisualization={onVisualization}/>
      : page ? <p role="alert">当前工作区的此工程没有调用记录 #{linkedId}。导入工程文件后，可从原工作区打开证据链接。</p>
      : <p role="status">正在读取调用记录…</p>}
  </section>;
  return <section aria-label="执行日志" className="execution-log">
    <div className="log-heading"><h3><ListTree size={15}/>{trace ? "同一链路 · 按发生顺序" : "执行日志"}</h3>
      {trace && onPlayTrace && <button className="log-link" disabled={!page?.calls.length} onClick={() => {
        setSelected(null);
        onPlayTrace(trace);
      }}><Play size={13}/>连续回放本轮调用</button>}
      {trace && <button className="log-link" onClick={() => onTrace(null)}>全部调用</button>}
    </div>
    {error && <p className="trace-error" role="alert">{error}</p>}
    {trace && <code className="trace-filter">{trace}</code>}
    {trace && <TurnSummary turn={agentTurn}/>}
    {page?.calls.length ? <ol className="execution-list" aria-label="工具执行列表">
      {page.calls.map(call => <li key={call.id}><button type="button" data-tool={call.tool} data-source={call.source}
        data-status={call.status} data-call-key={call.id} aria-expanded={selected?.id === call.id}
        onClick={() => inspect(call)}>
        <span className="execution-name">{operationTitle(tools, call.tool, call.title)}</span>
        <span className="execution-line"><span>{sources[call.source]}</span><time dateTime={call.started_at}>
          {timeFormatter.format(new Date(call.started_at))}</time>{call.duration_ms != null &&
          <span>{elapsedLabel(call.duration_ms)}</span>}<span className="execution-status"><Badge tone={statusTones[call.status]}>{statuses[call.status]}</Badge></span></span>
        {executionIntent(call) && <small className="execution-intent">{executionIntent(call)}</small>}
      </button></li>)}
    </ol> : !error && <p className="log-empty">{page ? "暂无工具执行记录。" : "正在读取调用日志…"}</p>}
    {(next != null || navigation.previous) && <nav aria-label="调用日志分页" className="log-pages">
      <button disabled={!navigation.previous} onClick={() => navigation.previous && movePage(navigation.previous)}><ChevronLeft size={13}/>上一页</button>
      <button disabled={next == null} onClick={() => {
        if (next == null || !page?.calls.length) return;
        // Pin the page we leave so arrivals do not move its rows when going back.
        const previous = { ...navigation, cursor: cursor ?? (page.calls[0].id + (trace ? -1 : 1)) };
        movePage({ cursor: next, previous });
      }}>下一页<ChevronRight size={13}/></button>
      {cursor != null && !trace && <button onClick={() => movePage({ previous: null })}>回到最新</button>}
    </nav>}
    {selected && <ExecutionDetails key={selected.id} call={selected} journal={journal} onPosition={onPosition} showTraversal={visible && !externalPlayback}
      onChain={trace ? undefined : onTrace} onVisualization={onVisualization}/>}
  </section>;
}

export default function ExecutionLog(props: Props) {
  const [trace, setTrace] = useState<string | null>(() => new URLSearchParams(location.search).get("trace_id"));
  const [linkedId, setLinkedId] = useState(() => new URLSearchParams(location.search).get("call"));
  function showCalls(nextTrace: string | null) {
    const url = new URL(location.href);
    if (linkedId !== null) {
      url.searchParams.delete("call");
      setLinkedId(null);
    }
    if (nextTrace) url.searchParams.set("trace_id", nextTrace);
    else url.searchParams.delete("trace_id");
    history.replaceState(history.state, "", url);
    setTrace(nextTrace);
  }
  return <CallPage key={linkedId === null ? (trace ?? "") : "call-" + linkedId}
    trace={trace} linkedId={linkedId} onTrace={showCalls} {...props}/>;
}
