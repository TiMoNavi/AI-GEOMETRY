import { useEffect, useRef, useState, type FormEvent } from "react";
import { Activity, ArrowUp, Box, Clock3, Cpu, LoaderCircle, Settings2, Square } from "lucide-react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { documentAgentUrl } from "../../api/documents";
import { EmptyState } from "../../components/ui/empty-state-clean";
import { GridBackground } from "../../components/ui/grid-background";
import { Badge } from "../../components/ui/badge-clean";
import { IconButton } from "../../components/ui/icon-button-clean";
import { Kbd } from "../../components/ui/kbd-clean";
import { ThinkingLoader } from "../../components/ui/thinking-loader-clean";
import TurnOperations from "./TurnOperations";
import { useAgentSession, type AgentEvent, type ProjectSettings } from "./agentSession";
import { AgentVerification } from "./AgentVerification";
import { TaskBriefPanel, useTaskBrief } from "./TaskBriefPanel";
import { recordedTargetLabels, type ReportedPartLabels } from "../history/spatialReview";
import "./agentChat.css";

const markdownComponents: Components = {
  table: ({children}) => <div className="agent-table-scroll"><table>{children}</table></div>,
};

function formatTime(timestamp: number) {
  return new Date(timestamp * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function formatTokens(value: number | undefined) {
  return typeof value === "number" ? new Intl.NumberFormat("zh-CN").format(value) : "—";
}

function formatDuration(milliseconds: number | null) {
  if (milliseconds === null) return "计时中";
  const seconds = Math.max(0, milliseconds / 1000);
  return seconds < 60 ? `${seconds.toFixed(1)} 秒` : `${Math.floor(seconds / 60)} 分 ${Math.round(seconds % 60)} 秒`;
}

export default function AgentChat({ enabled, taskBrief, onOpenTrace, onLabels }: {
  enabled: boolean;
  taskBrief: ReturnType<typeof useTaskBrief>;
  onOpenTrace: (traceId: string) => void;
  onLabels?: (labels: ReportedPartLabels) => void;
}) {
  const {state, error: connectionError, refresh, accept} = useAgentSession();
  const [draft, setDraft] = useState("");
  const [actionError, setError] = useState("");
  const error = actionError || connectionError;
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [settings, setSettings] = useState<ProjectSettings | null>(null);
  const [settingsDirty, setSettingsDirty] = useState(false);
  const [savingSettings, setSavingSettings] = useState(false);
  const [sending, setSending] = useState(false);
  const [retryingReview, setRetryingReview] = useState(false);
  const reviewRequest = useRef<{run_id: string; retry_id: string} | null>(null);
  const eventList = useRef<HTMLDivElement>(null);
  const messageField = useRef<HTMLTextAreaElement>(null);
  const followLatest = useRef(true);
  const briefStatus = taskBrief.record?.status;
  const needsStatement = briefStatus === "none";
  const canSend = Boolean(!taskBrief.submitting && state?.configured && (needsStatement || (briefStatus === "ready" && state.codex_available)));
  const briefVersion = taskBrief.record?.brief_version ?? 1;
  const briefCreated = taskBrief.record?.created_at;
  const hasConversation = briefCreated === undefined
    ? Boolean(state?.events.length)
    : Boolean(state?.turns?.some(turn => turn.started_at >= briefCreated));

  useEffect(() => {
    if (state) onLabels?.(recordedTargetLabels(state.events));
  }, [state, onLabels]);
  useEffect(() => {
    if (state && !settingsDirty) setSettings(state.project_settings);
  }, [state, settingsDirty]);
  useEffect(() => {
    const list = eventList.current;
    if (enabled && list && followLatest.current) list.scrollTop = list.scrollHeight;
  }, [enabled, state?.events.length, state?.status]);

  async function sendMessage(message: string) {
    if (!message || !canSend || sending || !enabled || state?.status === "running") return;
    setSending(true);
    setError("");
    try {
      if (needsStatement) {
        if (await taskBrief.submit({ task_statement: message })) setDraft("");
        return;
      }
      const response = await fetch(documentAgentUrl(), {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message, expected_version: briefVersion }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "AI 请求失败");
      followLatest.current = true;
      setDraft("");
      accept(result);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      setSending(false);
    }
  }

  async function saveSettings(event: FormEvent) {
    event.preventDefault();
    if (!settings) return;
    setSavingSettings(true);
    setError("");
    try {
      const response = await fetch(documentAgentUrl("settings"), {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ project_settings: settings }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "世界参数保存失败");
      setSettings(result.project_settings);
      setSettingsDirty(false);
      setSettingsOpen(false);
      await refresh();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      setSavingSettings(false);
    }
  }

  async function cancel() {
    try {
      await fetch(documentAgentUrl("cancel"), {
        method: "POST", headers: { "Content-Type": "application/json" }, body: "{}",
      });
      await refresh();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause));
    }
  }

  async function retryReview(runId: string) {
    if (!enabled || retryingReview || state?.status === "running") return;
    setRetryingReview(true);
    setError("");
    try {
      if (reviewRequest.current?.run_id !== runId) {
        reviewRequest.current = {run_id: runId, retry_id: crypto.randomUUID().replaceAll("-", "")};
      }
      const response = await fetch(documentAgentUrl("retry-verification"), {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(reviewRequest.current),
      });
      const nextState = await response.json();
      if (!response.ok) throw new Error(nextState.error || "未能继续验收");
      reviewRequest.current = null;
      accept(nextState);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause));
      await refresh();
    } finally {
      setRetryingReview(false);
    }
  }

  const running = state?.status === "running";
  const available = Boolean(state?.configured && state.codex_available);
  const turns = new Map((state?.turns ?? []).map(turn => [turn.trace_id, turn]));
  const lastEventIndex = new Map<string, number>();
  const activitiesByTrace = new Map<string, AgentEvent[]>();
  state?.events.forEach((item, index) => { if (item.trace_id) lastEventIndex.set(item.trace_id, index); });
  const latestTrace = state?.events.reduce((latest, item) =>
    item.trace_id && item.event_type === "activity" ? item.trace_id : latest, "");
  state?.events.forEach(item => {
    if (item.trace_id && item.event_type === "activity") {
      const activities = activitiesByTrace.get(item.trace_id) ?? [];
      activities.push(item);
      activitiesByTrace.set(item.trace_id, activities);
    }
  });
  return <section className="agent-chat" aria-label="工程 AI 会话" hidden={!enabled}>
    <div className="agent-chat-header">
      <span className="agent-model-icon" aria-hidden="true"><Cpu size={18}/></span>
      <div className="agent-model-info"><span>当前模型{state?.reasoning_effort && <> · {state.reasoning_effort}</>}</span>
        <strong>{state ? state.model || "尚未配置" : error ? "无法读取" : "读取中…"}</strong></div>
      {state && !running && <Badge tone={state.status === "failed" ? "danger" : available ? "info" : "neutral"}>
        {state.status === "failed" ? "失败" : available ? "就绪" : "待配置"}</Badge>}
      <IconButton label="设置世界参数" icon={<Settings2 size={16}/>} aria-expanded={settingsOpen}
        variant="secondary" disabled={!settings} onClick={() => {
        if (settingsOpen && state) { setSettings(state.project_settings); setSettingsDirty(false); }
        setSettingsOpen(value => !value);
      }}/>
    </div>
    {settingsOpen && settings && <form className="agent-settings" onSubmit={saveSettings}>
      <label>导入格宽（m）<input type="number" min="0.000001" max="10" step="any" value={settings.import_voxel_size_m}
        onChange={event => { setSettings({...settings, import_voxel_size_m: Number(event.target.value)}); setSettingsDirty(true); }}/></label>
      <label>最小计算格宽（m）<input type="number" min="0.000001" max={settings.import_voxel_size_m} step="any"
        value={settings.minimum_cell_size_m} onChange={event => { setSettings({...settings, minimum_cell_size_m: Number(event.target.value)}); setSettingsDirty(true); }}/></label>
      <p>导入与细化时均会执行最小计算格宽约束。</p>
      <button type="submit" disabled={savingSettings}>{savingSettings ? "保存中…" : "保存本工程参数"}</button>
    </form>}
    <div className="agent-events" aria-live="polite" ref={eventList} onScroll={event => {
      const list = event.currentTarget;
      followLatest.current = list.scrollHeight - list.scrollTop - list.clientHeight < 32;
    }}>
    {state && !state.codex_available && <p className="agent-chat-notice">未检测到 Codex CLI，请安装后重启工作台。</p>}
    {state && !state.configured && <p className="agent-chat-notice">请在 <code>.angrid/agent.json</code> 设置本地模型 API。密钥保存在本机。</p>}
    <TaskBriefPanel {...taskBrief} hasConversation={hasConversation}
      canStart={available && !running && !sending && enabled}
      canPlan={Boolean(state?.configured && !running && !sending && enabled)}
      start={() => void sendMessage(`请根据本工程的原始题面、补充说明和第 ${briefVersion} 版拆题清单开始解题。`)}/>
    {error && <p className="agent-chat-error" role="alert">{error}</p>}
    {state?.error && !error && <p className="agent-chat-error" role="alert">{state.error}</p>}
      {briefStatus === "none" && state && !state.events.length && !running && !error && !state.error && <GridBackground
        className="agent-chat-empty" color="rgba(148, 183, 255, .18)" size={26} speed={enabled ? 12 : 0} fade={92} reveal={false}>
        <EmptyState bare icon={<Box/>} title="提交原题" text="填写原题和限制，拆题 AI 会生成本工程的任务清单。"
          action={canSend && <button type="button" className="agent-write-link" onClick={() => messageField.current?.focus()}>
            填写题面<span aria-hidden="true">↘</span></button>}/>
      </GridBackground>}
      {state?.events.map((item, index) => {
        const turn = item.trace_id ? turns.get(item.trace_id) : undefined;
        const isLastTurnEvent = !!item.trace_id && lastEventIndex.get(item.trace_id) === index;
        const duration = turn?.duration_ms ?? (turn?.status === "running"
          ? Math.max(0, Date.now() - turn.started_at * 1000) : null);
        if (item.event_type === "activity") {
          if (!isLastTurnEvent || !item.trace_id) return null;
          const activities = activitiesByTrace.get(item.trace_id) ?? [];
          return <article key={`${item.created_at}-${index}`} data-role="assistant" data-kind="activity">
            <div><div className="agent-event-label"><span>本轮操作</span>
              <span><button type="button" onClick={() => onOpenTrace(item.trace_id!)}>播放本轮过程</button>
                <time>{formatTime(item.created_at)}</time></span></div>
              <TurnOperations trace={item.trace_id} activities={activities} active={turn?.status === "running"}
                initialOpen={item.trace_id === latestTrace} visible={enabled}/></div>
          </article>;
        }
        return <article key={`${item.created_at}-${index}`} data-role={item.role} data-kind={item.event_type}>
        <div><div className="agent-event-label"><span>{item.event_type === "progress" && <Activity size={13}/>}
          {item.role === "user" ? "你" : item.role === "system" ? "系统"
            : item.event_type === "message" ? "解题 AI 报告" : "工程 AI"}</span>
          <span>{item.trace_id && item.event_type !== "activity"
            && <button type="button" onClick={() => onOpenTrace(item.trace_id!)}>播放本轮过程</button>}
          <time>{formatTime(item.created_at)}</time></span></div>
          {item.role === "assistant" && item.event_type === "message"
            ? <div className="agent-markdown"><ReactMarkdown remarkPlugins={[remarkGfm]} components={markdownComponents}>{item.content}</ReactMarkdown></div>
            : <p className="agent-message-text">{item.content}</p>}</div>
        {isLastTurnEvent && turn && <div className="agent-turn-metrics" data-status={turn.status}>
          <span><Clock3 size={12}/>{formatDuration(duration)}</span>
          {turn.token_usage ? <>
            <span>{formatTokens(turn.token_usage.total_tokens)} tokens</span>
            <small>输入 {formatTokens(turn.token_usage.input_tokens)} · 缓存 {formatTokens(turn.token_usage.cached_input_tokens)} · 输出 {formatTokens(turn.token_usage.output_tokens)}{turn.token_usage.reasoning_output_tokens != null && ` · 推理 ${formatTokens(turn.token_usage.reasoning_output_tokens)}`}</small>
          </> : <small>{turn.status === "running" ? "等待模型用量" : "模型未返回 token 用量"}</small>}
        </div>}
        {isLastTurnEvent && item.trace_id && activitiesByTrace.has(item.trace_id) &&
          <TurnOperations trace={item.trace_id} activities={activitiesByTrace.get(item.trace_id)!}
            active={turn?.status === "running"} initialOpen={item.trace_id === latestTrace}
            visible={enabled}/>}
      </article>;
      })}
      <AgentVerification
        onRetry={retryReview} retrying={retryingReview}
        disabled={!enabled || running || sending || taskBrief.submitting}
        record={briefStatus !== "ready" || state?.task_outcome?.verification_status === "unverified" ||
          (state?.verification?.brief_version ?? 1) !== briefVersion ? null : state?.verification}
        hasReport={briefStatus === "ready" && Boolean(state?.events.some(item =>
          item.role === "assistant" && item.event_type === "message" && item.created_at >= (briefCreated ?? 0)))}/>
      {running && <div className="agent-working"><ThinkingLoader phases={["正在处理本轮任务"]} phase={0} size="sm" variant="plain"/></div>}
    </div>
    <form className="agent-composer" onSubmit={event => { event.preventDefault(); void sendMessage(draft.trim()); }}>
      <textarea ref={messageField} aria-label="发送给工程 AI" placeholder={needsStatement ? "粘贴原题和补充限制…" : "描述题目或几何约束…"} rows={2}
        maxLength={20000} value={draft} disabled={!canSend || running || !enabled}
        onChange={event => setDraft(event.target.value)} onKeyDown={event => {
          if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
            event.preventDefault(); event.currentTarget.form?.requestSubmit();
          }
        }}/>
      <div className="agent-composer-actions"><div className="agent-shortcuts">
        <span><Kbd keys="enter"/> 发送</span><span><Kbd keys={["shift", "enter"]}/> 换行</span></div>
        {running ? <button type="button" aria-label="停止 AI" title="停止 AI" onClick={() => void cancel()}><Square size={13} fill="currentColor"/></button>
          : <button type="submit" aria-label={needsStatement ? "提交原题并拆题" : "发送消息"}
              title={needsStatement ? "提交原题并拆题" : "发送消息"} disabled={!canSend || !draft.trim() || sending || !enabled}>
            {sending ? <LoaderCircle size={16}/> : <ArrowUp size={17}/>}</button>}</div>
    </form>
  </section>;
}
