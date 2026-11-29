import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { documentAgentUrl, invalidProjectPath } from "../../api/documents";
import type { VerificationState } from "./AgentVerification";

export interface AgentEvent {
  role: "user" | "assistant" | "system";
  event_type: string;
  content: string;
  trace_id?: string | null;
  created_at: number;
}

export interface AgentTurn {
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

export interface ProjectSettings {
  import_voxel_size_m: number;
  minimum_cell_size_m: number;
}

export interface AgentState {
  configured: boolean;
  model: string | null;
  reasoning_effort: string | null;
  codex_available: boolean;
  status: "idle" | "running" | "failed";
  error: string | null;
  events: AgentEvent[];
  turns?: AgentTurn[];
  verification?: VerificationState | null;
  task_outcome?: { status: string; execution_status: string; verification_status: string };
  project_settings: ProjectSettings;
}

interface AgentSession {
  state: AgentState | null;
  error: string;
  accept: (state: AgentState) => void;
  refresh: () => Promise<void>;
}

const Session = createContext<AgentSession | null>(null);

export function useAgentSession() {
  const session = useContext(Session);
  if (!session) throw new Error("工程 AI 会话尚未加载。");
  return session;
}

export function AgentSessionProvider({children}: {children: ReactNode}) {
  const [state, setState] = useState<AgentState | null>(null);
  const [error, setError] = useState("");
  const pending = useRef<AbortController | null>(null);

  const accept = useCallback((next: AgentState) => {
    pending.current?.abort();
    pending.current = null;
    setState(next);
    setError("");
  }, []);
  const refresh = useCallback(async (force = true) => {
    if (invalidProjectPath || (!force && pending.current)) return;
    pending.current?.abort();
    const controller = new AbortController();
    pending.current = controller;
    try {
      const response = await fetch(documentAgentUrl(), {cache: "no-store",
        signal: AbortSignal.any([controller.signal, AbortSignal.timeout(15000)])});
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "无法读取 AI 会话");
      if (!controller.signal.aborted) {
        setState(result);
        setError("");
      }
    } catch (cause) {
      if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      if (pending.current === controller) pending.current = null;
    }
  }, []);

  useEffect(() => {
    void refresh();
    return () => pending.current?.abort();
  }, [refresh]);
  const running = state?.status === "running";
  useEffect(() => {
    const timer = window.setInterval(() => void refresh(false), running ? 1000 : 5000);
    return () => window.clearInterval(timer);
  }, [running, refresh]);
  return <Session.Provider value={{state, error, accept, refresh}}>{children}</Session.Provider>;
}
