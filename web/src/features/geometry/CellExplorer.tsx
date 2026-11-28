import { useEffect, useState } from "react";
import { LeafSurfaceButton } from "../viewport/LeafSurfaceView";
import { RefineLeaf } from "./RefineLeaf";
import type { Frame, Vec3 } from "../../model/replay";
import type { Bounds } from "../../geometry/regionPicking";
import { callTool, type RegionRequest, type Snapshot, type ToolAction } from "../../api/session";

const states = { mixed: "混合", boundary: "边界", solid: "实心", empty: "空", unknown: "未知" };
const metres = (number: number) => String(Number(number.toPrecision(8)));
interface Cell {
  state: keyof typeof states;
  stored: boolean;
  depth: number;
  morton: number;
  size_m: number;
  bounds_m: Bounds;
}
interface Observation { cells: Cell[] }
interface Surface {
  patches: { face_id: number; dimension: number; vertices_m: Vec3[] }[];
  evidence: { patch_coverage: string };
  next_offset: number | null;
}
interface Props {
  frame: Frame;
  snapshot: Snapshot;
  entityId: string;
  partId: string;
  branch: string;
  step: number;
  canEdit: boolean;
  busy: boolean;
  act: (tool: ToolAction, args: Record<string, unknown>, message?: string) => Promise<void>;
  focusRegion?: (request: RegionRequest) => Promise<void>;
}

export default function CellExplorer({ frame, snapshot, entityId, partId, branch, step, canEdit, busy, act, focusRegion }: Props) {
  const [address, setAddress] = useState({ depth: 0, morton: 0 });
  const [attempt, setAttempt] = useState(0);
  const [read, setRead] = useState<{ key: string; cells?: Cell[]; error?: string } | null>(null);
  const key = JSON.stringify([branch, step, entityId, partId, address, attempt]);
  const sessionId = snapshot.state.session_id;
  useEffect(() => {
    let active = true;
    callTool<Observation>("geometry-observe-cells", { branch, step, entity_id: entityId, part_id: partId,
      ...address, levels: 1, max_nodes: 9 }, { branch, session_id: sessionId })
      .then(({ result }) => { if (active) setRead({ key, cells: result.cells }); })
      .catch(error => { if (active) setRead({ key, error: String(error) }); });
    return () => { active = false; };
  }, [address, branch, entityId, key, partId, sessionId, step]);
  const page = read?.key === key ? read : undefined;
  const cells = page?.cells;
  const current = cells?.[0];
  if (!current) return <div>{page?.error ? <><p role="alert">{page.error}</p>
    <button onClick={() => { setAddress({ depth: 0, morton: 0 }); setAttempt(n => n + 1); }}>重读根格</button>
  </> : <output>读取立方格…</output>}</div>;
  const { depth, morton, size_m: width, bounds_m: bounds } = current;
  const shared = snapshot.state.region_focus;
  const sharedHere = shared?.branch === branch && shared.step === step && shared.entity_id === entityId
    && shared.part_id === partId && shared.depth != null && shared.morton != null;
  return <section className="cell-explorer" aria-label="立方格观察">
    <output data-depth={depth} data-morton={morton} data-state={current.state}>第 {depth} 层 · Morton {morton} · {states[current.state]} · 边长 {metres(width)} 米</output>
    <small>局部范围（米）<br/>{bounds.min.map(metres).join(", ")} 至 {bounds.max.map(metres).join(", ")}</small>
    {depth > 0 && <button type="button" onClick={() => setAddress({ depth: depth - 1, morton: Math.floor(morton / 8) })}>返回父格</button>}
    {sharedHere && (depth !== shared.depth || morton !== shared.morton) && <button type="button"
      onClick={() => setAddress({ depth: shared.depth!, morton: shared.morton! })}>转到场景共享格</button>}
    {focusRegion && current.stored && <button type="button" disabled={busy} onClick={() =>
      void focusRegion({ branch, step, address: { entity_id: entityId, part_id: partId, depth, morton } })}>在场景共享此格</button>}
    {cells && cells.length > 1 && <div className="cell-children" aria-label="子格">
      {cells.slice(1).map(cell => <button type="button" key={cell.morton}
        data-state={cell.state} data-morton={cell.morton} onClick={() => setAddress({ depth: cell.depth, morton: cell.morton })}>
        <strong>{cell.morton % 8} · {states[cell.state]}</strong><small>{metres(cell.size_m)} 米</small>
      </button>)}
    </div>}
    {current.state === "boundary" && <>
      <LeafSurfaceButton {...{sessionId, entityId, partId, branch, step, depth, morton}}/>
      <CellSurface key={key} {...{ sessionId, branch, step, entityId, partId, depth, morton }}/>
      {canEdit && <RefineLeaf {...{entityId, partId, depth, width, bounds, act}} version={frame.version} disabled={busy}/>}
    </>}
  </section>;
}

function CellSurface({ sessionId, branch, step, entityId, partId, depth, morton }: {
  sessionId: string; branch: string; step: number; entityId: string; partId: string; depth: number; morton: number;
}) {
  const [pages, setPages] = useState<Surface[]>([]);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const last = pages.at(-1);
  async function load() {
    setPending(true); setError("");
    try {
      const { result } = await callTool<Surface>("geometry-read-cell-surface", { branch, step,
        entity_id: entityId, part_id: partId, depth, morton, offset: last?.next_offset ?? 0, limit: 16 },
        { branch, session_id: sessionId });
      setPages(previous => [...previous, result]);
    } catch (reason) { setError(String(reason)); }
    finally { setPending(false); }
  }
  return <div className="cell-surface">
    {(!last || last.next_offset !== null) && <button type="button" disabled={pending}
      onClick={() => void load()}>{last ? "读取下一页局部面" : "读取边界格局部面"}</button>}
    {last && <>
      <output>已读 {pages.reduce((n, page) => n + page.patches.length, 0)} 片局部证据</output>
      <small>{last.evidence.patch_coverage === "complete_for_source_mesh" ? "候选覆盖源网格" : "覆盖限于已记录候选"}
        {last.next_offset != null ? " · 还有下一页" : " · 已读完"}</small>
      {pages.flatMap(page => page.patches).map(patch => <details key={patch.face_id}>
        <summary>面 {patch.face_id} · {["点接触", "线接触", "面片"][patch.dimension]}</summary>
        <small>局部顶点（米）</small>
        {patch.vertices_m.map((p, i) => <div key={i}>{p.map(metres).join(", ")}</div>)}
      </details>)}
    </>}
    {error && <p role="alert">{error}</p>}
  </div>;
}
