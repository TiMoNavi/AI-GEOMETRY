import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { Activity, Bot, Clock3, LoaderCircle, Send, Settings2, Square } from "lucide-react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { documentAgentUrl } from "../../api/documents";
import TurnOperations from "./TurnOperations";
import { recordedTargetLabels, type ReportedPartLabels } from "../history/spatialReview";
import "./agentChat.css";

const markdownComponents: Components = {
  table: ({children}) => <div className="agent-table-scroll"><table>{children}</table></div>,
};

interface AgentEvent {
  role: "user" | "assistant" | "system";
  event_type: string;
  content: string;
  trace_id?: string | null;
  created_at: number;
}

interface AgentTurn {
  trace_id: string;
  started_at: number;
  finished_at: number | null;
  duration_ms: number | null;
  status: "running" | "completed" | "failed" | "cancelled" | "interrupted";
  model: string | null;
  reasoning_effort: string | null;
  token_usage: {
    input_tokens?: number;
    cached_input_tokens?: number;
    output_tokens?: number;
    reasoning_output_tokens?: number;
    total_tokens?: number;
    source?: string;
  } | null;
}

interface ProjectSettings {
  import_voxel_size_m: number;
  minimum_cell_size_m: number;
}

interface AgentState {
  configured: boolean;
  model: string | null;
  reasoning_effort: string | null;
  codex_available: boolean;
  status: "idle" | "running" | "failed";
  error: string | null;
  events: AgentEvent[];
  turns?: AgentTurn[];
  project_settings: ProjectSettings;
}

async function readAgentState(): Promise<AgentState> {
  const response = await fetch(documentAgentUrl(), { cache: "no-store" });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || "无法读取 AI 会话");
  return result;
}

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

export default function AgentChat({ enabled, onOpenTrace, onLabels }: {
  enabled: boolean;
  onOpenTrace: (traceId: string) => void;
  onLabels?: (labels: ReportedPartLabels) => void;
}) {
  const [state, setState] = useState<AgentState | null>(null);
  const [draft, setDraft] = useState("");
  const [error, setError] = useState("");
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [settings, setSettings] = useState<ProjectSettings | null>(null);
  const [settingsDirty, setSettingsDirty] = useState(false);
  const [savingSettings, setSavingSettings] = useState(false);
  const [sending, setSending] = useState(false);
  const endOfEvents = useRef<HTMLDivElement>(null);

  const refresh = useCallback(async () => {
    try {
      const current = await readAgentState();
      setState(current);
      onLabels?.(recordedTargetLabels(current.events));
      if (!settingsDirty) setSettings(current.project_settings);
      setError("");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause));
    }
  }, [settingsDirty, onLabels]);

  useEffect(() => { void refresh(); }, [refresh]);
  useEffect(() => {
    const timer = window.setInterval(() => { void refresh(); }, state?.status === "running" ? 1000 : 5000);
    return () => window.clearInterval(timer);
  }, [refresh, state?.status]);
  useEffect(() => { endOfEvents.current?.scrollIntoView({ block: "end" }); }, [state?.events.length]);

  async function sendMessage(event: FormEvent) {
    event.preventDefault();
    const message = draft.trim();
    if (!message || sending || state?.status === "running") return;
    setSending(true);
    setError("");
    try {
      const response = await fetch(documentAgentUrl(), {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "AI 请求失败");
      setDraft("");
      setState(result);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      setSending(false);
      void refresh();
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

  const running = state?.status === "running";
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
      <div><Bot size={17}/><strong>工程 AI</strong></div>
      <button type="button" aria-label="设置世界参数" title="设置世界参数" onClick={() => {
        if (settingsOpen && state) { setSettings(state.project_settings); setSettingsDirty(false); }
        setSettingsOpen(value => !value);
      }}>
        <Settings2 size={16}/>
      </button>
    </div>
    {settingsOpen && settings && <form className="agent-settings" onSubmit={saveSettings}>
      <label>导入格宽（m）<input type="number" min="0.000001" max="10" step="any" value={settings.import_voxel_size_m}
        onChange={event => { setSettings({...settings, import_voxel_size_m: Number(event.target.value)}); setSettingsDirty(true); }}/></label>
      <label>最小计算格宽（m）<input type="number" min="0.000001" max={settings.import_voxel_size_m} step="any"
        value={settings.minimum_cell_size_m} onChange={event => { setSettings({...settings, minimum_cell_size_m: Number(event.target.value)}); setSettingsDirty(true); }}/></label>
      <p>导入与细化时均会执行最小计算格宽约束。</p>
      <button type="submit" disabled={savingSettings}>{savingSettings ? "保存中…" : "保存本工程参数"}</button>
    </form>}
    <div className="agent-chat-model">
      <span>{state?.configured ? `${state.model} · ${state.reasoning_effort}` : "AI 配置缺失"}</span>
      <span data-status={running ? "running" : state?.status ?? "idle"}>{running ? "运行中" : state?.status === "failed" ? "失败" : "就绪"}</span>
    </div>
    {!state?.codex_available && <p className="agent-chat-notice">未检测到 Codex CLI，请安装后重启工作台。</p>}
    {!state?.configured && <p className="agent-chat-notice">请在 .angrid/agent.json 设置本地模型 API。密钥不进入工程存档或浏览器回执。</p>}
    {error && <p className="agent-chat-error" role="alert">{error}</p>}
    {state?.error && !error && <p className="agent-chat-error" role="alert">{state.error}</p>}
    <div className="agent-events" aria-live="polite">
      {!state?.events.length && <div className="agent-chat-empty">发送题目或几何任务。AI 会读取 Skill，通过本工程 MCP 导入和操作模型。</div>}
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
              <span><button type="button" onClick={() => onOpenTrace(item.trace_id!)}>查看本轮调用</button>
                <time>{formatTime(item.created_at)}</time></span></div>
              <TurnOperations trace={item.trace_id} activities={activities} active={turn?.status === "running"}
                initialOpen={item.trace_id === latestTrace} visible={enabled}/></div>
          </article>;
        }
        return <article key={`${item.created_at}-${index}`} data-role={item.role} data-kind={item.event_type}>
        <div><div className="agent-event-label"><span>{item.event_type === "progress" && <Activity size={13}/>}
          {item.role === "user" ? "你" : item.event_type === "activity" ? "工具活动" : "AI"}</span>
          <span>{item.trace_id && item.event_type !== "activity"
            && <button type="button" onClick={() => onOpenTrace(item.trace_id!)}>查看本轮调用</button>}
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
      {running && <div className="agent-working"><LoaderCircle size={15}/>正在分析并调用工程工具…</div>}
      <div ref={endOfEvents}/>
    </div>
    <form className="agent-composer" onSubmit={sendMessage}>
      <textarea aria-label="发送给工程 AI" placeholder="描述题目、约束或需要验证的几何关系…" rows={3}
        maxLength={20000} value={draft} disabled={!state?.configured || !state.codex_available || running || !enabled}
        onChange={event => setDraft(event.target.value)} onKeyDown={event => {
          if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
            event.preventDefault(); event.currentTarget.form?.requestSubmit();
          }
        }}/>
      <div><small>Enter 发送 · Shift+Enter 换行</small>
        {running ? <button type="button" aria-label="停止 AI" onClick={() => void cancel()}><Square size={15}/></button>
          : <button type="submit" aria-label="发送消息" disabled={!draft.trim() || sending || !state?.configured || !state.codex_available}>
            {sending ? <LoaderCircle size={15}/> : <Send size={15}/>}</button>}</div>
    </form>
  </section>;
}
