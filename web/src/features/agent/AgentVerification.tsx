export const verificationLabels = {
  solving: "解题中", verifying: "正在核对原题和工程证据", exporting: "正在导出并回读交付文件",
  revising: "已退回，正在重新解题", passed: "验收通过", stopped: "返工后仍有未完成项，已停止",
  failed: "验收流程失败", cancelled: "已取消", interrupted: "验收流程已中断", skipped: "已按要求跳过验收",
};

interface VerificationRound {
  attempt: number;
  status: "passed" | "needs_revision";
  summary: string;
  feedback: string;
  checks: {requirement: string; status: "passed" | "needs_revision"; evidence: string[]; reason: string}[];
  artifacts: {filename: string; download_url: string; triangle_count: number}[];
}

export interface VerificationState {
  run_id: string;
  can_retry?: boolean;
  brief_version?: number;
  status: keyof typeof verificationLabels;
  rounds: VerificationRound[];
  error?: string;
}

export function AgentVerification({record, hasReport, onRetry, retrying = false, disabled = false}: {
  record?: VerificationState | null; hasReport?: boolean;
  onRetry?: (runId: string) => void; retrying?: boolean; disabled?: boolean;
}) {
  if (!record?.run_id) return hasReport ? <section className="agent-brief" aria-label="独立验收">
    <h3>独立验收</h3><p role="status">本轮解题报告尚无独立验收结论。</p>
  </section> : null;
  return <section className="agent-brief" aria-label="独立验收">
    <h3>独立验收</h3>
    <p role="status">{verificationLabels[record.status]}</p>
    {record.rounds.map((round, i) => <details key={round.attempt} open={i === record.rounds.length - 1}>
      <summary>第 {round.attempt} 次验收 · {round.status === "passed" ? "通过" : "未通过"}</summary>
      <p>{round.summary}</p>
      <ul>{round.checks.map((check, j) => <li key={j}>
        <strong>{check.status === "passed" ? "通过" : "待完成"} · {check.requirement}</strong>
        <p>{check.reason}</p>
        {check.evidence.length > 0 && <small>依据 {check.evidence.join("、")}</small>}
      </li>)}</ul>
      {round.feedback && <p>{round.feedback}</p>}
      {record.status === "passed" && round.status === "passed" && round.artifacts.length > 0 && <>
        <h4>交付文件</h4>
        <ul>{round.artifacts.map(file => <li key={file.download_url}>
          <a href={file.download_url} download={file.filename}>{file.filename}</a>
          {" · "}{file.triangle_count.toLocaleString("zh-CN")} 个三角面
        </li>)}</ul>
      </>}
    </details>)}
    {record.error && <p role="alert">{record.error}</p>}
    {record.can_retry && onRetry && <Button type="button" variant="secondary" icon={<RotateCw size={14}/>}
      disabled={disabled || retrying} loading={retrying} onClick={() => onRetry(record.run_id)}>
      继续验收已提交的答复
    </Button>}
  </section>;
}
import { RotateCw } from "lucide-react";
import { Button } from "../../components/ui/button-clean";

