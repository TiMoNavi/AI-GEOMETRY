import { useAgentSession } from "./agentSession";
import { verificationLabels } from "./AgentVerification";
import type { TaskBriefState } from "../../api/documents";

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

export default function QuestionCoverage({brief}: {brief: TaskBriefState | null}) {
  const {state} = useAgentSession();
  const events = state?.events.filter(event => event.created_at >= (brief?.created_at ?? 0)) ?? [];
  const latestQuestion = [...events].reverse().find(event => event.role === "user" && event.event_type === "message");
  const review = state?.verification;
  if (brief && review?.run_id && (review.brief_version ?? 1) === (brief.brief_version ?? 1)
      && state?.task_outcome?.verification_status !== "unverified" &&
      (!latestQuestion?.trace_id || latestQuestion.trace_id === review.run_id)) {
    const last = review.rounds.at(-1);
    return <section className="question-coverage" aria-label="题目逐项验收">
      <h3>题目逐项验收</h3>
      <p role="status">{verificationLabels[review.status]}</p>
      {last && <details className="question-coverage-details" open={last.status === "needs_revision"}>
        <summary>第 {last.attempt} 次验收 · {last.checks.filter(item => item.status === "passed").length}/{last.checks.length} 项通过</summary>
        <ul>{last.checks.map((item, index) => <li key={index} data-status={item.status === "passed" ? "answered" : "open"}>
          <span aria-hidden="true">{item.status === "passed" ? "✓" : "○"}</span>
          <span><b>{item.status === "passed" ? "通过" : "待完成"}</b>{item.requirement}。{item.reason}</span>
        </li>)}</ul>
      </details>}
    </section>;
  }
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
    <h3>解题 AI 自报情况</h3>
    {!latestQuestion && <p>发送题目后，这里会显示各个问题的回答状态。</p>}
    {latestQuestion && !answer && <p>{state?.status === "running" ? "正在分析本题…" : "本题尚无最终回答。"}</p>}
    {answer && <p>本轮解题报告尚无独立验收结论。</p>}
    {coverage.length > 0 && <details className="question-coverage-details">
      <summary>自报已回答 {counts.answered} 项 · 部分回答 {counts.partial} 项 · 待回答 {counts.open} 项</summary>
      <ul>{coverage.map((item, index) => <li key={`${index}-${item.text}`}>
        <span><b>{item.status === "answered" ? "已回答" : item.status === "partial" ? "部分回答" : "待回答"}</b>{item.text}</span>
      </li>)}</ul>
    </details>}
  </section>;
}
