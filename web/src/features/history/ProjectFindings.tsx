import { useEffect, useRef, useState } from "react";
import { BookOpenCheck } from "lucide-react";
import { callTool } from "../../api/session";
import { useToolCatalog } from "../tools/toolCatalog";

export interface SurfaceRegion {
  id: string; label: string; entity_id: string; part_id: string; face_ids: number[];
}

export interface Finding {
  id: string; title: string; summary: string; branch: string; step: number; world_version: number;
  details?: Record<string, unknown>; evidence_call_ids?: (string | number)[];
  evidence_source?: {document_id: string | null; calls: Record<string, {tool: string; status: string}>};
}

export function surfaceRegions(finding: Finding) {
  const rows = finding.details?.surface_regions;
  if (!Array.isArray(rows)) return [];
  return rows.filter((r): r is SurfaceRegion => r && typeof r.id === "string" && typeof r.label === "string" &&
    typeof r.entity_id === "string" && typeof r.part_id === "string" && Array.isArray(r.face_ids) &&
    r.face_ids.length > 0 && r.face_ids.every((i: unknown) => typeof i === "number" && Number.isInteger(i) && i >= 0));
}

function PartRelations({ details }: { details: Finding["details"] }) {
  const rows = details?.part_relations;
  if (!Array.isArray(rows)) return null;
  const relations = rows.filter(row => row && typeof row.source === "string" && typeof row.label === "string" &&
    typeof row.target === "string" && typeof row.evidence === "string");
  if (!relations.length) return null;
  return <details className="part-relations" open><summary>部位关系（{relations.length}）</summary>
    <table aria-label="部位关系"><thead><tr><th scope="col">几何关系</th><th scope="col">依据</th></tr></thead>
      <tbody>{relations.map(({ source, label, target, evidence }, index) =>
        <tr key={index}><td>{source} <strong>{label}</strong> {target}</td><td>{evidence}</td></tr>
      )}</tbody>
    </table>
  </details>;
}

export default function ProjectFindings({ sessionId, revision, open }: {
  sessionId: string; revision: number; open: (finding: Finding) => void;
}) {
  const { tools } = useToolCatalog();
  const supported = tools.has("project-list-findings");
  const [rows, setRows] = useState<Finding[]>([]);
  const [error, setError] = useState("");
  const initial = useRef<URLSearchParams | null>(new URLSearchParams(location.search));
  useEffect(() => {
    if (!supported) return;
    let active = true;
    callTool<{ findings: Finding[] }>("project-list-findings", {}, { session_id: sessionId, backgroundSync: true })
      .then(reply => { if (active) { setRows(reply.result.findings); setError(""); } })
      .catch(reason => { if (active) setError(String(reason)); });
    return () => { active = false; };
  }, [supported, sessionId, revision]);
  useEffect(() => {
    const query = initial.current;
    const linked = query && rows.find(f => f.id === query.get("finding") &&
      (!query.has("finding_step") || String(f.step) === query.get("finding_step")) &&
      (!query.has("finding_branch") || f.branch === query.get("finding_branch")));
    if (linked) { initial.current = null; open(linked); }
  }, [rows, open]);
  if (!supported || (!rows.length && !error)) return null;
  return <section aria-label="工程结果" className="project-findings">
    <h3><BookOpenCheck size={15}/>工程结果</h3>
    {error && <p role="alert">{error}</p>}
    {rows.map(f => <article key={JSON.stringify([f.branch, f.step, f.id])}>
      <h4>{f.title}</h4><p>{f.summary}</p>
      <button className="finding-open" onClick={() => open(f)}>
        {surfaceRegions(f).length ? "查看标注曲面" : "查看结果快照"}</button>
      <span className="finding-step">{f.branch} · 第 {f.step} 步</span>
      <PartRelations details={f.details}/>
      <details><summary>依据与回执</summary>
        {!!f.evidence_call_ids?.length && (f.evidence_source
          ? <ul aria-label="原工程证据调用">{f.evidence_call_ids.map(id => {
            const receipt = f.evidence_source?.calls?.[String(id)];
            return <li key={id}>原工程调用 #{id} · {receipt
              ? `${receipt.tool}（${receipt.status}）` : "完整回执保存在原工作区"}</li>;
          })}</ul>
          : <nav aria-label="证据调用">{f.evidence_call_ids.map(id =>
            <a key={id} href={"?call=" + encodeURIComponent(id)}>#{id}</a>)}</nav>)}
        <pre>{JSON.stringify(Object.fromEntries(Object.entries(f.details ?? {})
          .filter(([key]) => key !== "surface_regions")), null, 2)}</pre>
      </details>
    </article>)}
  </section>;
}
