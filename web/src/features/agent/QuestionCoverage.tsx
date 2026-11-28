import { useEffect, useState } from "react";
import { documentAgentUrl } from "../../api/documents";
import { recordedTargetLabels, type ReportedPartLabels } from "../history/spatialReview";

interface AgentEvent {
  role: "user" | "assistant" | "system";
  event_type: string;
  content: string;
  trace_id?: string | null;
}

interface AgentState {
  status: "idle" | "running" | "failed";
  events: AgentEvent[];
}

interface CoverageItem {
  status: "answered" | "partial" | "open";
  text: string;
}

function readCoverage(report: string): CoverageItem[] {
  const lines = report.split(/\r?\n/);
  const start = lines.findIndex(line => /^#{1,3}\s*(?:问题回答情况|题目回答情况|关键点覆盖)\s*$/u.test(line));
  if (start < 0) return [];

  const items: CoverageItem[] = [];
  for (const line of lines.slice(start + 1)) {
    if (/^#{1,3}\s/u.test(line)) break;
    const match = line.match(/^\s*[-*]\s+\[([xX~ ])\]\s+(.+)$/u);
    if (!match) continue;
    items.push({
      status: match[1].toLowerCase() === "x" ? "answered" : match[1] === "~" ? "partial" : "open",
      text: match[2].replace(/\*\*(.*?)\*\*/gu, "$1").replace(/`([^`]+)`/gu, "$1").trim(),
    });
  }
  return items;
}

export default function QuestionCoverage({onPartLabels}: {onPartLabels?: (labels: ReportedPartLabels) => void} = {}) {
  const [state, setState] = useState<AgentState | null>(null);

  useEffect(() => {
    let active = true;
    let timer = 0;
    const refresh = async () => {
      try {
        const response = await fetch(documentAgentUrl(), { cache: "no-store" });
        if (!response.ok) return;
        const next = await response.json() as AgentState;
        if (active) {
          setState(next);
          onPartLabels?.(recordedTargetLabels(next.events));
        }
      } catch {
        // Keep the last available coverage while the agent service reconnects.
      } finally {
        if (active) timer = window.setTimeout(refresh, state?.status === "running" ? 1200 : 5000);
      }
    };
    void refresh();
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [state?.status, onPartLabels]);

  const events = state?.events ?? [];
  const latestQuestion = [...events].reverse().find(event => event.role === "user" && event.event_type === "message");
  const answer = latestQuestion?.trace_id
    ? [...events].reverse().find(event => event.role === "assistant" && event.event_type === "message"
      && event.trace_id === latestQuestion.trace_id)
    : undefined;
  const coverage = answer ? readCoverage(answer.content) : [];
  const counts = {
    answered: coverage.filter(item => item.status === "answered").length,
    partial: coverage.filter(item => item.status === "partial").length,
    open: coverage.filter(item => item.status === "open").length,
  };

  return <section className="question-coverage" aria-label="题目回答覆盖">
    <h3>题目回答覆盖</h3>
    {!latestQuestion && <p>发送题目后，这里会显示各个问题的回答状态。</p>}
    {latestQuestion && !answer && <p>{state?.status === "running" ? "正在分析本题…" : "本题尚无最终回答。"}</p>}
    {answer && coverage.length === 0 && <p>报告未标注逐项回答状态。</p>}
    {coverage.length > 0 && <details className="question-coverage-details">
      <summary>已回答 {counts.answered} · 部分回答 {counts.partial} · 待回答 {counts.open}</summary>
      <ul>{coverage.map((item, index) => <li key={`${index}-${item.text}`} data-status={item.status}>
        <span aria-hidden="true">{item.status === "answered" ? "✓" : item.status === "partial" ? "◐" : "○"}</span>
        <span><b>{item.status === "answered" ? "已回答" : item.status === "partial" ? "部分回答" : "待回答"}</b>{item.text}</span>
      </li>)}</ul>
    </details>}
  </section>;
}
