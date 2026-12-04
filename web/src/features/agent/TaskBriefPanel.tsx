import { useEffect, useRef, useState } from "react";
import { ArrowUpRight, ListChecks, RotateCw } from "lucide-react";
import { Button } from "../../components/ui/button-clean";
import { ThinkingLoader } from "../../components/ui/thinking-loader-clean";
import { getTaskBrief, submitTaskBrief, type TaskBrief, type TaskBriefRequest, type TaskBriefState } from "../../api/documents";

const sections: [keyof TaskBrief, string][] = [
  ["tasks", "任务"], ["constraints", "限制"], ["inputs", "已有输入"], ["unknowns", "待确认"],
  ["steps", "建议步骤"], ["deliverables", "交付物"],
];
const segmentNames: Record<string, string> = {
  compact: "完整规划", scope: "任务与交付", materials: "约束与材料", steps: "执行步骤",
};
const requestStates: Record<string, string> = { completed: "完成", timeout: "超时", failed: "失败", cancelled: "已停止" };
const changedModels: Record<string, string> = {
  absent_from_current_snapshot: "当前快照中已移除", geometry_changed: "几何已修改",
};

function seconds(value: number) {
  return `${(value / 1000).toFixed(1)} 秒`;
}

export function useTaskBrief() {
  const [record, setRecord] = useState<TaskBriefState | null>(null);
  const [readError, setReadError] = useState("");
  const [actionError, setActionError] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const pending = useRef(false);
  const generation = useRef(0);

  useEffect(() => {
    let active = true;
    let timer: number;
    async function read() {
      const requestGeneration = generation.current;
      try {
        const next = await getTaskBrief();
        if (!active || requestGeneration !== generation.current) return;
        setRecord(next);
        setReadError("");
        timer = window.setTimeout(read, next.status === "running" ? 1200 : 5000);
      } catch (cause) {
        if (!active || requestGeneration !== generation.current) return;
        setReadError(cause instanceof Error ? cause.message : String(cause));
        timer = window.setTimeout(read, 5000);
      }
    }
    void read();
    return () => { active = false; window.clearTimeout(timer); };
  }, [refresh]);

  async function submit(source?: TaskBriefRequest) {
    if (pending.current) return false;
    pending.current = true;
    generation.current++;
    setSubmitting(true);
    setActionError("");
    try {
      const next = await submitTaskBrief(source);
      generation.current++;
      setRecord(next);
      setReadError("");
      return true;
    } catch (cause) {
      setActionError(cause instanceof Error ? cause.message : String(cause));
      return false;
    } finally {
      pending.current = false;
      setSubmitting(false);
      setRefresh(value => value + 1);
    }
  }
  return { record, error: actionError || readError, submitting, submit };
}

function BriefSections({brief}: {brief: Partial<TaskBrief>}) {
  return sections.map(([key, title]) => {
    const items = brief[key];
    return items?.length ? <div key={key}>
      <h4>{title}</h4><ul>{items.map((text, i) => <li key={i}>{text}</li>)}</ul>
    </div> : null;
  });
}

export function TaskBriefPanel({ record, error, submitting, submit, start, canStart, canPlan, hasConversation }:
  ReturnType<typeof useTaskBrief> & { start: () => void; canStart: boolean; canPlan: boolean; hasConversation: boolean }) {
  const [clarification, setClarification] = useState("");
  if (!record || record.status === "none") return error
    ? <p className="agent-chat-error" role="alert">读取拆题清单失败 · {error}</p> : null;
  const progress = record.planning_progress;
  const completed = progress?.completed_segments.length ?? 0;
  const latest = progress?.requests.at(-1);
  const segmentCount = latest?.context.segment === "compact" ? 1 : 3;
  const segmentName = segmentNames[latest?.context.segment ?? ""];
  const phase = latest?.first_output_ms != null ? `已接收 ${latest.output_chars} 字符`
    : latest?.headers_ms != null ? "等待正文" : "等待响应";
  const shown = record.status === "ready" ? record.brief : progress?.partial_brief;
  const briefVersion = record.brief_version ?? 1;
  const scene = record.planning_scene;
  const originalConstraints = record.original_constraints ?? record.task_constraints;
  return <section className="agent-brief" aria-label="独立 AI 拆题">
    <h3><ListChecks size={17} aria-hidden="true"/>拆题清单 · 第 {briefVersion} 版</h3>
    {scene && <p className="agent-brief-snapshot">规划快照 · {scene.branch} 第 {scene.step} 步 · {scene.entity_count} 个对象
      {scene.models?.length > 0 && <> · {scene.models.map(model => {
        const change = changedModels[model.status ?? ""];
        return change ? `${model.name}（${change}）` : model.name;
      }).join("、")}</>}</p>}
    {record.status === "running" && <ThinkingLoader
      phases={[segmentName ? `${segmentName} · ${phase} · 已保存 ${completed}/${segmentCount} 段` : scene ? "正在生成拆题清单" : "正在准备工程模型与规划快照"]}
      phase={0} variant="plain" size="sm"/>}
    {record.status === "failed" && <>
      <p role="alert">拆题失败 · {record.error || "未生成清单"}</p>
      <Button type="button" variant="secondary" disabled={!canPlan || submitting} icon={<RotateCw size={14}/>}
        onClick={() => void submit({ expected_version: briefVersion })}>{completed ? "继续拆题" : "重试本版拆题"}</Button>
    </>}
    {error && <p className="agent-chat-error" role="alert">{error}</p>}
    {shown && (record.status === "ready" || completed > 0) && <details open={!hasConversation}>
      <summary>{record.status === "ready" ? "查看任务与交付要求" : `已保存 ${completed}/${segmentCount} 段规划`}</summary>
      <BriefSections brief={shown}/>
    </details>}
    {progress && progress.requests.length > 0 && <details>
      <summary>查看规划请求耗时</summary>
      <ul>{progress.requests.map(r => <li key={r.started_at}>
        {segmentNames[r.context.segment ?? ""] ?? "规划"} · {requestStates[r.event] ?? "进行中"} · {seconds(r.elapsed_ms)}
        {r.body_sent_ms != null && ` · 发完请求 ${seconds(r.body_sent_ms)}`}
        {r.headers_ms != null && ` · 收到响应头 ${seconds(r.headers_ms)}`}
        {r.first_output_ms == null ? " · 尚未收到正文" : ` · 首字 ${seconds(r.first_output_ms)}`}
        {r.last_output_ms != null && ` · 最近输出 ${seconds(r.last_output_ms)} · ${r.output_chars} 字符`}
      </li>)}</ul>
    </details>}
    <details>
      <summary>查看原始输入</summary>
      <h4>题面</h4><p className="agent-brief-source">{record.task_statement}</p>
      {originalConstraints && <><h4>补充限制</h4><p className="agent-brief-source">{originalConstraints}</p></>}
      {record.solution_guidance && <><h4>参考解法</h4><p className="agent-brief-source">{record.solution_guidance}</p></>}
      {Boolean(record.attachment_names?.length) && <><h4>附件</h4>
        <ul>{record.attachment_names?.map(name => <li key={name}>{name}</li>)}</ul></>}
    </details>
    {!!record.clarifications?.length && <details><summary>历次补充说明</summary>
      <ul>{record.clarifications.map(item => <li key={item.version}>第 {item.version} 版 · {item.text}</li>)}</ul>
    </details>}
    {!!record.brief_history?.length && <details><summary>查看历史清单</summary>
      {record.brief_history.map(item => <details key={item.brief_version}><summary>第 {item.brief_version} 版</summary>
        {item.brief && <BriefSections brief={item.brief}/>}
        {item.error && <p>{item.error}</p>}
      </details>)}
    </details>}
    {record.status !== "running" && <details><summary>重新理解提示词</summary>
      <form className="agent-brief-replan" onSubmit={async event => {
        event.preventDefault();
        if (canPlan && !submitting && await submit({ clarification: clarification.trim(), expected_version: briefVersion })) setClarification("");
      }}>
        <label htmlFor="task-clarification">补充说明（可选）</label>
        <textarea id="task-clarification" rows={3} maxLength={20000} value={clarification} disabled={!canPlan || submitting}
          placeholder="可补充测量基准或修正要求。留空将按当前工程模型重新拆题。"
          onChange={event => setClarification(event.target.value)}/>
        <Button type="submit" variant="secondary" disabled={!canPlan || submitting} icon={<RotateCw size={14}/>}>根据当前模型重新拆题</Button>
      </form>
    </details>}
    {record.status === "ready" &&
      <Button type="button" iconRight={<ArrowUpRight size={15}/>} disabled={!canStart || submitting} onClick={start}>
        {briefVersion > 1 ? `按第 ${briefVersion} 版清单解题` : hasConversation ? "再次按清单解题" : "按清单开始解题"}</Button>}
  </section>;
}
