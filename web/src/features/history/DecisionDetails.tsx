import { useState } from "react";
import type { DecisionCandidate, VisualizationReceipt } from "../../model/visualization";
import { operationTitle, useToolCatalog } from "../tools/toolCatalog";
import { decisionFrame } from "./decisionReview";
import "./decisionDetails.css";

const strategies: Record<string, string> = {
  auto: "自动选格", jev: "Jev 排序", local: "本地排序", all: "全部入选", all_eligible: "有结构证据的区域全部入选",
  only_action: "唯一可用动作", none: "未进行选择",
};
const statuses: Record<string, string> = {
  candidate_limit: "候选数量超限", incomplete_observation: "观察尚未完成",
  insufficient_evidence: "结构证据不足", no_candidates: "没有候选区域", proposed: "已提出建议",
};
const reasons: Record<string, string> = {
  timeout: "请求超时", not_configured: "服务未配置", invalid_configuration: "服务配置无效",
  unexpected_model: "返回模型与配置不符", invalid_response: "返回结果无效",
  http_error: "服务请求失败", transport_error: "服务连接失败",
};
const actionNames: Record<string, string> = {
  survey_axial_levels: "检查轴向特征高度", measure_axial_section: "测量轴向截面",
};
const symbols: Record<string, string> = {
  "#": "实体", "~": "当前格宽的边界", "+": "混合格", ":": "较粗格的边界", "?": "未知", ".": "全程已知为空",
};

function Projections({candidate}: {candidate: DecisionCandidate}) {
  const views = Object.entries(candidate.projections ?? {});
  if (!views.length) return null;
  const present = new Set(views.flatMap(([, rows]) => rows.join("").split("")));
  return <div className="decision-projections" aria-label="候选区域投影">
    <p>部件局部投影 · 每格汇总一整条射线</p>
    <div className="decision-grids">{views.map(([plane, rows]) =>
      <figure key={plane}><figcaption>{plane.toUpperCase()}</figcaption>
        <pre>{rows.map((row, y) => <span className="decision-grid-row" key={y}>{Array.from(row, (symbol, x) =>
          <i key={x} data-symbol={symbol}>{symbol}</i>)}</span>)}</pre>
      </figure>)}</div>
    <div className="decision-symbols">{Object.entries(symbols).filter(([symbol]) => present.has(symbol)).map(([symbol, label]) =>
      <span key={symbol}><code data-symbol={symbol}>{symbol}</code> {label}</span>)}</div>
  </div>;
}

export default function DecisionDetails({receipt, onInspect, onPause}: {
  receipt: VisualizationReceipt;
  onInspect?: (frame: VisualizationReceipt) => void;
  onPause?: () => void;
}) {
  const {tools} = useToolCatalog();
  const [open, setOpen] = useState(false);
  const [focused, setFocused] = useState("");
  const decision = receipt.decision;
  if (!decision) return null;
  const {candidates, selected_ids: selected} = decision;
  const region = decision.kind === "regions";
  const name = (id: string) => region ? id : actionNames[id] ?? id;
  const actualStrategy = decision.strategy_used;
  const requested = decision.strategy_requested;
  const result = selected.length ? `${region ? "入选" : "建议"} ${selected.map(name).join("、")}` :
    statuses[decision.status ?? ""] ?? decision.status ?? "未记录入选项";
  const candidate = candidates.find(entry => entry.id === (focused || (selected.length === 1 ? selected[0] : undefined)));
  const counts = [
    decision.candidate_count !== undefined && `${decision.candidate_count} 个候选`,
    decision.eligible_candidate_count !== undefined && `${decision.eligible_candidate_count} 个有结构证据`,
    decision.unknown_only_count !== undefined && decision.unknown_only_count > 0 && `${decision.unknown_only_count} 个仅有未知格`,
    decision.region_budget !== undefined && `最多选 ${decision.region_budget} 个`,
  ].filter(Boolean).join(" · ");
  function inspect(id: string) {
    setFocused(id);
    if (receipt.snapshot && region) onInspect?.(decisionFrame(receipt, id || undefined));
  }
  return <details className="decision-details" aria-label={region ? "区域选择" : "后续观察建议"}
    onToggle={event => {
      const expanded = event.currentTarget.open;
      setOpen(expanded);
      if (expanded) onPause?.();
      else if (focused) inspect("");
    }}>
    <summary><strong>{region ? "区域选择" : "后续观察建议"}</strong> · {decision.candidate_count !== undefined && `${decision.candidate_count} 个候选 · `}{result}
      {actualStrategy && <small> · {strategies[actualStrategy] ?? actualStrategy}</small>}</summary>
    {open && <div className="decision-body">
      {decision.goal && <p>目标 · {decision.goal}</p>}
      {counts && <p>{counts}</p>}
      {requested === "auto" && !decision.fallback_reason && <p>自动选格 · {strategies[actualStrategy ?? ""] ?? actualStrategy}</p>}
      {decision.fallback_reason && <p>策略回退 · {requested && (strategies[requested] ?? requested) + " → "}
        {strategies[actualStrategy ?? ""] ?? actualStrategy}（{reasons[decision.fallback_reason] ?? decision.fallback_reason}）</p>}
      {decision.partial && <p>回执只保留了部分选择信息，可查看 {candidates.length} 个候选的记录。</p>}
      {region && candidates.length > 0 && <label>检查候选区域
        <select value={focused} onChange={event => {onPause?.(); inspect(event.target.value);}}>
          <option value="">本次入选区域</option>
          {candidates.map(entry => <option key={entry.id} value={entry.id}>
            {entry.id}{selected.includes(entry.id) ? " · 已入选" : " · 候选"}
          </option>)}
        </select></label>}
      {!region && candidates.length > 0 && <ul aria-label="候选动作">{candidates.map(entry =>
        <li key={entry.id}>{name(entry.id)}{selected.includes(entry.id) && <strong> · 已建议</strong>}</li>)}</ul>}
      {candidate && <>
        {region && <p>{candidate.id}{candidate.target && ` · ${candidate.target.part_id ?? candidate.target.entity_id} · 深度 ${candidate.target.depth} · Morton ${candidate.target.morton}`}
          {candidate.has_structure_evidence !== undefined && (candidate.has_structure_evidence ? " · 有结构证据" : " · 仅有未知格")}
          {(!candidate.target || !receipt.snapshot) && " · 缺少空间定位记录"}</p>}
        {candidate.description && <p>{candidate.description}</p>}
        <Projections candidate={candidate}/>
      </>}
      {decision.next_tool && <p>建议下一次调用 · <span title={decision.next_tool}>{operationTitle(tools, decision.next_tool)}</span></p>}
    </div>}
  </details>;
}
