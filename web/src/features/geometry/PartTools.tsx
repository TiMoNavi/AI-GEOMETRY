import { useState, type FormEvent } from "react";
import type { Frame } from "../../model/replay";
import CellExplorer from "./CellExplorer";
import type { Bounds } from "../../geometry/regionPicking";
import { callTool, type RegionRequest, type Snapshot, type ToolAction } from "../../api/session";

export type PartOperation = "geometry-observe-cells" | "geometry-extract-part" | "geometry-split-part" | "geometry-split-components";
interface Props {
  frame: Frame;
  snapshot: Snapshot;
  branch: string;
  step: number;
  canEdit: boolean;
  busy: boolean;
  operation: PartOperation;
  title: string;
  act: (tool: ToolAction, args: Record<string, unknown>, message?: string) => Promise<void>;
  focusRegion?: (request: RegionRequest) => Promise<void>;
}
function PartAction({ frame, busy, canEdit, act, operation, title,
  entityId, partId, bounds, lastPart }: Props & { entityId: string; partId: string; bounds?: Bounds; lastPart: boolean }) {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [keepSide, setKeepSide] = useState("both");
  const split = operation === "geometry-split-part";
  const createsEntity = !split || keepSide === "both";
  const midpoint = bounds?.min.map((low, axis) => low + (bounds.max[axis] - low) / 2) ?? [0, 0, 0];
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    const target = { entity_id: entityId, part_id: partId };
    setError(""); setPending(true);
    try {
      const newId = String(fields.get("new_id") ?? "").trim();
      if (createsEntity && (!newId || frame.entities?.some(entity => entity.id === newId))) {
        throw new Error("请填写尚未使用的实体 ID。");
      }
      const args = { ...target, base_version: frame.version };
      if (operation === "geometry-extract-part") {
        await act(operation, { ...args, new_entity_id: newId }, title);
      } else {
        const vector = (name: string) => fields.getAll(name).map(Number);
        const normal = vector("normal"), point = vector("point");
        if (!normal.some(n => n !== 0)) throw new Error("平面法向量至少需要一个非零分量。");
        const side = createsEntity ? { positive_entity_id: newId } : { keep_side: keepSide };
        await act("geometry-split-part", { ...args, ...side, plane_point_m: point, plane_normal: normal }, title);
      }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    } finally { setPending(false); }
  }
  return <form onSubmit={submit}>
    <fieldset disabled={busy || pending || !canEdit}>
      {split && <label>保留部分<select value={keepSide} onChange={event => setKeepSide(event.target.value)}>
        <option value="both">两侧分别保留</option><option value="positive">仅保留法向正侧</option>
        <option value="negative">仅保留法向负侧</option>
      </select></label>}
      {createsEntity && <label>{split ? "正侧新实体 ID" : "新实体 ID"}<input name="new_id" required/></label>}
      {operation === "geometry-extract-part" && <small>{lastPart
        ? "此部件将成为新的子实体，原实体保留为装配。"
        : "所选部件将从原实体移出，其余部件留在原实体。"}</small>}
      {split && <>
        <small>{createsEntity ? "法向指向新实体一侧。负侧保留在原实体。" : "所选一侧封口后保存在原实体中。"}</small>
        {[{ name: "point", label: "平面上一点（局部米）", defaults: midpoint },
          { name: "normal", label: "平面法向量", defaults: [1, 0, 0] }].map(group =>
          <fieldset key={group.name} className="part-vector"><legend>{group.label}</legend>
            {["X", "Y", "Z"].map((axis, i) => <label key={axis}>{axis}
              <input type="number" step="any" required name={group.name} defaultValue={group.defaults[i]}
                aria-label={`${group.label} ${axis}`}/></label>)}
          </fieldset>)}
      </>}
      <button type="submit">{pending ? "处理中…" : title}</button>
    </fieldset>
    {error && <p role="alert">{error}</p>}
  </form>;
}

interface SplitCandidate {
  component_id: string; kind: string; face_count: number; cavity_count: number | null; bounds_m: Bounds;
}
const componentKinds: Record<string, string> = {
  solid_body: "实体", open_surface: "开放曲面", unresolved_closed_surface: "封闭曲面（材料归属未定）",
};
function SplitComponents({ entityId, partId, assetRef, frame, branch, snapshot, canEdit, busy, act }:
  Props & {entityId: string; partId: string; assetRef: string}) {
  const [preview, setPreview] = useState<SplitCandidate[]>();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  async function inspect() {
    setError(""); setPending(true);
    try {
      const { result } = await callTool<{components: SplitCandidate[]}>("geometry-preview-split-components",
        {asset_ref: assetRef, part_id: partId}, {branch, session_id: snapshot.state.session_id,
          source_message: "预览所选部件可独立提取的壳体"}, 60000);
      setPreview(result.components);
    } catch (reason) { setError(String(reason)); }
    finally { setPending(false); }
  }
  const boundsText = (v: number[]) => v.map(n => Number(n.toPrecision(5))).join(", ");
  return <div className="component-split">
    <small>沿源网格共享边查找独立壳体。可判定归属的封闭内腔随实体保留。</small>
    <button type="button" onClick={() => void inspect()} disabled={pending || busy || !assetRef}>
      {pending ? "分析中…" : "预览拆件"}</button>
    {preview && <><output>可独立提取 {preview.length} 件</output>
      {preview.length === 1 && <small>按共享边和内腔归属只得到一组。提取局部特征时，可另外指定面区。</small>}
      {preview.map(c => <details key={c.component_id}><summary>{c.component_id} · {c.face_count} 面</summary>
        <small>{componentKinds[c.kind] ?? c.kind} · {c.cavity_count === null ? "内腔数未定" : c.cavity_count + " 处封闭内腔"}<br/>
          局部范围（米） {boundsText(c.bounds_m.min)} 至 {boundsText(c.bounds_m.max)}</small>
      </details>)}
      {preview.length > 1 && <small>子件按导入时的格宽重建体素。已有的局部加密需在子件上重新执行。</small>}
    </>}
    <button type="button" disabled={!preview || preview.length < 2 || busy || pending || !canEdit} onClick={() =>
      void act("geometry-split-components", {base_version: frame.version, entity_id: entityId, part_id: partId,
        asset_ref: assetRef}, "按连通性拆分 " + entityId + " 的 " + partId)}>拆为独立子件</button>
    {error && <p role="alert">{error}</p>}
  </div>;
}

export default function PartTools(props: Props) {
  const entities = (props.frame.entities ?? []).filter(e => e.part_ids?.length);
  const [entityId, setEntityId] = useState(() => entities.find(e => e.id === props.frame.selection[0])?.id ?? entities[0]?.id ?? "");
  const [choice, setChoice] = useState("");
  const selected = entities.find(e => e.id === entityId) ?? entities[0];
  const parts = selected?.part_ids ?? [];
  const partId = parts.includes(choice) ? choice : parts[0];
  if (!entities.length) return <p>当前步骤没有含部件的几何实体。</p>;
  return <div className="model-import">
    <label>目标实体<select value={selected?.id ?? ""} onChange={event => { setEntityId(event.target.value); setChoice(""); }}>
      {entities.map(e => <option key={e.id}>{e.id}</option>)}
    </select></label>
    <label>目标部件<select value={partId ?? ""} onChange={event => setChoice(event.target.value)}>
      {parts.map(id => <option key={id}>{id}</option>)}
    </select></label>
    {selected && partId && (props.operation === "geometry-observe-cells"
      ? <CellExplorer key={JSON.stringify([selected.id, partId])} {...props} entityId={selected.id} partId={partId}/>
      : props.operation === "geometry-split-components"
      ? <SplitComponents key={JSON.stringify([selected.id, partId, selected.geometry_ref])} {...props} entityId={selected.id}
          partId={partId} assetRef={selected.geometry_ref ?? ""}/>
      : <PartAction key={JSON.stringify([selected.id, partId])} {...props} entityId={selected.id}
          partId={partId} bounds={selected.part_bounds_m?.[partId]} lastPart={parts.length === 1}/>)}
  </div>;
}
