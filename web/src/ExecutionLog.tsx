import { useEffect, useRef, useState } from "react";
import { Activity, ChevronLeft, ChevronRight, ListTree } from "lucide-react";
import { documentId } from "./documents";
import { toolTitle, useToolCatalog } from "./toolCatalog";
import { LeafSurfaceButton } from "./LeafSurfaceView";
import { callTool } from "./session";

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
const methodLabels = { direct: "直接计算", octree: "八叉树", mixed: "混合计算" };
const stages: Record<string, string> = {
  received: "收到请求", session: "进入会话", dispatch: "分派工具",
  compute: "执行计算", receipt: "复用回执", committed: "提交事务", reply: "返回结果",
  failed: "执行失败", interrupted: "执行中断",
};

async function readLog(query: URLSearchParams, signal: AbortSignal): Promise<LogPage> {
  const response = await fetch("/api/documents/" + encodeURIComponent(documentId) + "/calls?" + query, {
    signal: AbortSignal.any([signal, AbortSignal.timeout(8000)]), cache: "no-store",
  });
  if (!response.ok) throw new Error("读取调用日志失败（HTTP " + response.status + "）");
  return response.json();
}

const measurementFields: [string, string, string?][] = [
  ["angle_deg", "较小平面夹角", "°"],
  ["penetration", "运动中穿入实体"], ["end_support_contact", "终点承托接触"],
  ["first_boundary_contact_t_exact", "首次边界接触 t"], ["accepted_count", "匹配候选数"],
  ["permutations_tested", "已检验对应"], ["search_complete", "匹配搜索已完成"],
  ["solid_relation", "实体关系"], ["boundary_relation", "边界交集"], ["interiors_overlap", "内部重叠"],
  ["relation", "几何关系"], ["distance_interval_m", "距离区间", "m"],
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

function ExecutionDetails({ call, onPosition, onChain }: {
  call: Execution; onPosition?: (p: ExecutionPosition) => void; onChain?: (id: string) => void;
}) {
  const { tools } = useToolCatalog();
  const leaf = recordedLeaf(call);
  const result = call.result as {branch?: string; step?: number; world_version?: number} | null;
  const measured = result && typeof result.branch === "string" && typeof result.step === "number"
    ? {branch: result.branch, step: result.step} : null;
  const cursor = call.after ?? call.before;
  const turn = call.tool === "geometry-rotate" && call.args && typeof call.args === "object"
    ? call.args as { angle_deg?: number; pivot_m?: number[]; axis?: string | number[] } : null;
  return <section aria-label="执行详情" className="execution-detail" data-tool={call.tool} data-status={call.status}>
    <h3><Activity size={14}/>执行详情</h3>
    <strong className="execution-name">{call.title ?? toolTitle(tools, call.tool)}</strong>
    <a className="log-link" href={"/project/" + encodeURIComponent(documentId) + "/?call=" + call.id}>
      调用记录 #{call.id} 的链接</a>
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
    <details className="log-json"><summary>输入参数</summary><pre>{JSON.stringify(call.args, null, 2)}</pre></details>
    {call.request && Object.keys(call.request).length > 0 &&
      <details className="log-json"><summary>请求上下文</summary><pre>{JSON.stringify(call.request, null, 2)}</pre></details>}
    {call.result != null && <details className="log-json"><summary>结果摘要</summary><pre>{JSON.stringify(call.result, null, 2)}</pre></details>}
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
  visible: boolean;
  onPosition?: (position: ExecutionPosition) => void;
  onLinkedSnapshot?: (position: { branch: string; step: number; tip: number }) => void;
}

function CallPage({ trace, linkedId, onTrace, visible, onPosition, onLinkedSnapshot }: Props & {
  trace: string | null; linkedId: string | null; onTrace: (id: string | null) => void;
}) {
  const { tools } = useToolCatalog();
  const [navigation, setNavigation] = useState<LogPageCursor>({ previous: null });
  const cursor = navigation.cursor;
  const [page, setPage] = useState<LogPage | null>(null);
  const [selected, setSelected] = useState<Execution | null>(null);
  const [error, setError] = useState("");
  const runningId = selected?.status === "running" ? selected.id : null;
  const linked = linkedId === null ? null : page?.calls[0];
  const previewed = useRef<number | null>(null);
  useEffect(() => {
    if (!linked || linked.status !== "ok" || !onLinkedSnapshot || previewed.current === linked.id) return;
    const cursor = linked.after ?? linked.before;
    if (!cursor) return;
    const result = (linked.result ?? {}) as { branch?: unknown; step?: unknown };
    const branch = typeof result.branch === "string" ? result.branch : cursor.branch;
    const step = typeof result.step === "number" && Number.isSafeInteger(result.step) && result.step >= 0
      ? result.step : cursor.head;
    const tip = branch === cursor.branch ? Math.max(step, cursor.tip) : step;
    previewed.current = linked.id;
    onLinkedSnapshot({ branch, step, tip });
  }, [linked, onLinkedSnapshot]);
  useEffect(() => {
    if (!visible) return;
    const controller = new AbortController();
    const params = new URLSearchParams({ limit: "20" });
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

  function movePage(next: LogPageCursor) {
    setPage(null);
    setSelected(null);
    setNavigation(next);
  }
  const next = trace ? page?.next_after : page?.next_before;
  if (linkedId !== null) return <section aria-label="执行日志" className="execution-log">
    <div className="log-heading"><h3><ListTree size={15}/>执行日志</h3>
      <button className="log-link" onClick={() => onTrace(null)}>全部调用</button></div>
    {error ? <p className="trace-error" role="alert">{error}</p>
      : linked ? <ExecutionDetails call={linked} onPosition={onPosition} onChain={onTrace}/>
      : page ? <p role="alert">当前工作区的此工程没有调用记录 #{linkedId}。导入工程文件后，可从原工作区打开证据链接。</p>
      : <p role="status">正在读取调用记录…</p>}
  </section>;
  return <section aria-label="执行日志" className="execution-log">
    <div className="log-heading"><h3><ListTree size={15}/>{trace ? "同一链路 · 按发生顺序" : "执行日志"}</h3>
      {trace && <button className="log-link" onClick={() => onTrace(null)}>全部调用</button>}
    </div>
    {error && <p className="trace-error" role="alert">{error}</p>}
    {trace && <code className="trace-filter">{trace}</code>}
    {page?.calls.length ? <ol className="execution-list" aria-label="工具执行列表">
      {page.calls.map(call => <li key={call.id}><button type="button" data-tool={call.tool} data-source={call.source}
        data-status={call.status} data-call-key={call.id} aria-expanded={selected?.id === call.id}
        onClick={() => setSelected(selected?.id === call.id ? null : call)}>
        <span className="execution-name">{call.title ?? toolTitle(tools, call.tool)}</span>
        <span className="execution-line"><span>{sources[call.source]}</span><time dateTime={call.started_at}>
          {timeFormatter.format(new Date(call.started_at))}</time><span className="execution-status">{statuses[call.status]}</span></span>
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
    {selected && <ExecutionDetails key={selected.id} call={selected} onPosition={onPosition} onChain={trace ? undefined : onTrace}/>}
  </section>;
}

export default function ExecutionLog(props: Props) {
  const [trace, setTrace] = useState<string | null>(null);
  const [linkedId, setLinkedId] = useState(() => new URLSearchParams(location.search).get("call"));
  function showCalls(nextTrace: string | null) {
    if (linkedId !== null) {
      const url = new URL(location.href);
      url.searchParams.delete("call");
      history.replaceState(history.state, "", url);
      setLinkedId(null);
    }
    setTrace(nextTrace);
  }
  return <CallPage key={linkedId === null ? (trace ?? "") : "call-" + linkedId}
    trace={trace} linkedId={linkedId} onTrace={showCalls} {...props}/>;
}
