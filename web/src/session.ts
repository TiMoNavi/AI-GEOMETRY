import { useCallback, useEffect, useRef, useState } from "react";
import { loadTimeline, type Timeline } from "./replay";

interface SessionState {
  session_id: string;
  branch: string;
  branches: string[];
  head: number;
  tip: number;
  revision: number;
  world_version: number;
  selection: string[];
  can_undo: boolean;
  can_redo: boolean;
}

export interface Snapshot {
  state: SessionState;
  timeline: Timeline;
}

type HistoryAction = "history_undo" | "history_redo" | "history_switch";
export type ToolAction = HistoryAction | "generate_stack" | "select_top" | "translate";
type ToolArgs = Record<string, unknown>;
interface ToolReply {
  status: string;
  state: SessionState;
  result?: { record?: unknown };
  error?: string;
  error_code?: string;
}

async function callTool(tool: string, args: ToolArgs, writeState?: SessionState, sourceMessage?: string) {
  const body = JSON.stringify(writeState
    ? { tool, args, tool_version: 1, call_id: crypto.randomUUID(), branch: writeState.branch,
        session_id: writeState.session_id, expected_revision: writeState.revision, source_message: sourceMessage }
    : { tool, args });
  let canRetry = writeState !== undefined;
  for (;;) {
    let response: Response | undefined;
    let content: string;
    try {
      response = await fetch("/api/tools/call", {
        method: "POST",
        signal: AbortSignal.timeout(10000),
        headers: { "Content-Type": "application/json" },
        body,
      });
      content = await response.text();
    } catch (error) {
      if (!canRetry || (response && !response.ok)) throw error;
      canRetry = false;
      continue;
    }
    if (!response.headers.get("Content-Type")?.includes("application/json")) {
      throw new Error("请检查本地工作台服务是否正在运行。");
    }
    const reply: ToolReply = JSON.parse(content);
    if (!response.ok || reply.status !== "ok") {
      if (reply.error_code === "session_conflict") {
        throw new Error("工作会话已更换，请核对新会话后重试。");
      }
      if (reply.error_code === "revision_conflict" || reply.error_code === "branch_conflict") {
        throw new Error("会话已更新，请核对当前执行位置后重试。");
      }
      throw new Error(reply.error || `请求失败（${response.status}）`);
    }
    return reply;
  }
}

function message(error: unknown) {
  return error instanceof Error ? error.message : String(error);
}

export function useSession() {
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [connectionError, setConnectionError] = useState("");
  const [actionError, setActionError] = useState("");
  const [busy, setBusy] = useState(false);
  const writing = useRef(false);
  const lastState = useRef<SessionState | null>(null);
  const request = useRef(0);

  const refresh = useCallback(async (full = false) => {
    const id = ++request.current;
    try {
      if (!full && lastState.current) {
        const { state } = await callTool("history_read", { limit: 0 });
        if (id !== request.current) return;
        if (state.session_id === lastState.current.session_id && state.revision === lastState.current.revision) {
          setConnectionError("");
          return;
        }
      }
      const { state, result } = await callTool("history_read", { include_record: true, limit: 0 });
      if (id !== request.current) return;
      if (typeof state.session_id !== "string" || !state.session_id) {
        throw new Error("本地服务未返回工作会话 ID。");
      }
      const timeline = loadTimeline(result?.record);
      if (state.branch !== timeline.branch || state.tip !== timeline.steps.length ||
          !Number.isInteger(state.head) || state.head < 0 || state.head > state.tip) {
        throw new Error("分支的执行位置与记录不一致。");
      }
      lastState.current = state;
      setSnapshot({ state, timeline });
      setConnectionError("");
    } catch (error) {
      if (id === request.current) {
        lastState.current = null;
        setConnectionError(message(error));
      }
    }
  }, []);

  useEffect(() => {
    let active = true;
    let timer: number;
    async function poll() {
      if (!writing.current) await refresh();
      if (active) timer = window.setTimeout(poll, 1200);
    }
    void poll();
    return () => { active = false; ++request.current; window.clearTimeout(timer); };
  }, [refresh]);

  async function act(tool: ToolAction, args: ToolArgs = {}, sourceMessage?: string) {
    if (writing.current || !snapshot) return;
    writing.current = true;
    ++request.current;
    setBusy(true);
    setActionError("");
    try {
      await callTool(tool, args, snapshot.state, sourceMessage);
    } catch (error) {
      setActionError(message(error));
    } finally {
      // Also fetch the actual state after a conflict or an interrupted response.
      await refresh(true);
      writing.current = false;
      setBusy(false);
    }
  }
  return { snapshot, connectionError, actionError, busy, act };
}
