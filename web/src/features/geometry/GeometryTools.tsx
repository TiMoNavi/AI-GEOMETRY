import { useEffect, useState } from "react";
import { toolTitle, useToolCatalog, type ToolProperty as Property } from "../tools/toolCatalog";
import PartTools, { type PartOperation } from "./PartTools";
import ParametricPartsForm from "./ParametricPartsForm";
import type { Frame } from "../../model/replay";
import { callTool, type RegionRequest, type Snapshot, type ToolAction } from "../../api/session";

type Args = Record<string, unknown>;
type Operation = "generate_chair_asset" | "geometry-create-plate" | "geometry-edit-plate-hole"
  | "geometry-create-assembly" | "geometry-reparent-entity" | "geometry-rotate" | "geometry-edit-parametric-parts"
  | "model-export-geometry" | PartOperation;
interface Bounds { min: number[]; max: number[] }
interface Preview { preview_ref: string; hole_bounds_m: Bounds; plate_bounds_m: Bounds }
interface Hole { width_m: number; depth_m: number; center_m: number[] }
interface Props {
  frame: Frame;
  snapshot: Snapshot;
  branch: string;
  step: number;
  canEdit: boolean;
  busy: boolean;
  act: (tool: ToolAction, args: Args, message?: string, traceId?: string) => Promise<void>;
  addModel: (tool: string, args: Args, id: string, description: string) => Promise<void>;
  focusRegion?: (request: RegionRequest) => Promise<void>;
}

const operations: Record<Operation, string> = {
  "generate_chair_asset": "生成参数椅子", "geometry-create-plate": "生成平板",
  "geometry-edit-plate-hole": "编辑平板通孔", "geometry-create-assembly": "创建装配",
  "geometry-reparent-entity": "更改父部件", "geometry-observe-cells": "逐层观察立方格",
  "geometry-rotate": "绕枢轴旋转",
  "geometry-edit-parametric-parts": "联动部件尺寸与轮廓",
  "geometry-extract-part": "提取为独立实体", "geometry-split-part": "用平面拆分部件",
  "geometry-split-components": "按连通性拆件",
  "model-export-geometry": "导出三角网格",
};
const lengths: Record<string, string> = {
  width_m: "宽", depth_m: "深", thickness_m: "厚", height_m: "高", voxel_size_m: "格宽",
  seat_bottom_m: "座面底部高度", seat_thickness_m: "座面厚", leg_width_m: "腿宽", back_thickness_m: "靠背厚",
};
const exportLabels: Record<string, string> = {
  parts: "保留独立部件", assembly: "整件并集外壳", auto: "自动", voxel: "占据格外壳", exact: "精确几何",
  source: "当前源三角面",
};

function downloadMesh(data: string, name: string) {
  const bytes = Uint8Array.from(atob(data), c => c.charCodeAt(0));
  const url = URL.createObjectURL(new Blob([bytes], { type: "model/gltf-binary" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function PlatePreview({ plate, hole }: { plate: Bounds; hole: Bounds }) {
  const width = plate.max[0] - plate.min[0];
  const depth = plate.max[1] - plate.min[1];
  const holeWidth = hole.max[0] - hole.min[0];
  const holeDepth = hole.max[1] - hole.min[1];
  const aspect = width / depth;
  return <>
    <output>孔宽 × 孔深（mm） {[holeWidth, holeDepth].map(n => Number((n * 1000).toPrecision(8))).join(" × ")}</output>
    <div className="plate-plan" aria-label="通孔俯视预览"
      style={{ aspectRatio: aspect, width: 150 * Math.min(1, aspect) }}>
      <i style={{
        left: `${100 * (hole.min[0] - plate.min[0]) / width}%`,
        bottom: `${100 * (hole.min[1] - plate.min[1]) / depth}%`,
        width: `${100 * holeWidth / width}%`,
        height: `${100 * holeDepth / depth}%`,
      }}/>
    </div>
  </>;
}

export default function GeometryTools(props: Props) {
  const { tools: catalog, error } = useToolCatalog();
  const [choice, setChoice] = useState<Operation>("generate_chair_asset");
  const [open, setOpen] = useState(false);
  const supportsReadOnly = (id: string) => id === "model-export-geometry" ||
    id === "geometry-observe-cells" || id === "geometry-split-components";
  const operation = props.canEdit || supportsReadOnly(choice) ? choice : "model-export-geometry";
  const definition = catalog.get(operation);
  const key = JSON.stringify([operation, props.branch, operation === "geometry-observe-cells" ? null : props.step, props.snapshot.state.session_id]);
  return <details className="geometry-controls native-tools" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>建模、装配与网格导出</summary>
    {open && <>
      <label>操作<select aria-label="操作" value={operation} onChange={event => setChoice(event.target.value as Operation)}>
        {Object.entries(operations).map(([id, title]) => <option key={id} value={id}
          disabled={!catalog.has(id) || (!props.canEdit && !supportsReadOnly(id))}>{toolTitle(catalog, id, title)}</option>)}
      </select></label>
      {props.canEdit && operation !== "geometry-rotate" && (props.frame.entities ?? []).length > 0 && <label>场景选区
        <select disabled={props.busy} value={props.frame.selection.length === 1 ? props.frame.selection[0] : ""}
          onChange={event => void props.act("select_ids", {ids: event.target.value ? [event.target.value] : []}, "选择场景实体")}>
          <option value="">选择实体或装配</option>
          {props.frame.entities?.map(entity => <option key={entity.id} value={entity.id}>
            {entity.parent_id ? entity.parent_id + " / " : ""}{entity.id}{entity.kind === "assembly" ? "（装配）" : ""}
          </option>)}
        </select></label>}
      {error && <p role="alert">{error}</p>}
      {definition && (operation === "geometry-rotate"
        ? <RotationForm key={key} {...props}/>
        : operation === "geometry-edit-parametric-parts"
        ? <ParametricPartsForm key={key} {...props}/>
        : operation === "geometry-observe-cells" || operation === "geometry-extract-part" ||
          operation === "geometry-split-part" || operation === "geometry-split-components"
        ? <PartTools key={key} {...props} operation={operation} title={operations[operation]}/>
        : <OperationForm key={key} {...props} operation={operation} schema={definition.inputSchema.properties}/>)}
    </>}
  </details>;
}

function RotationForm({ frame, busy, canEdit, act }: Props) {
  const entities = frame.entities ?? [];
  const [target, setTarget] = useState(frame.selection.length || !entities.length ? "selection" : "id:" + entities[0].id);
  const [axis, setAxis] = useState("z");
  const [direction, setDirection] = useState(["1", "1", "1"]);
  const [angle, setAngle] = useState("90");
  const [pivot, setPivot] = useState(["0", "0", "0"]);
  const ids = target === "scene" ? entities.filter(e => !e.parent_id).map(e => e.id)
    : target === "selection" ? frame.selection : [target.slice(3)];
  const valid = ids.length > 0 && pivot.every(s => s.trim() !== "" && Number.isFinite(Number(s))) &&
    angle.trim() !== "" && Number.isFinite(Number(angle)) && (axis !== "custom" ||
      (direction.every(s => s.trim() !== "" && Number.isFinite(Number(s))) && direction.some(s => Number(s) !== 0)));
  return <form className="model-import" onSubmit={event => {
    event.preventDefault();
    if (valid && canEdit && !busy) void act("geometry-rotate", {base_version: frame.version, ids,
      pivot_m: pivot.map(Number), axis: axis === "custom" ? direction.map(Number) : axis, angle_deg: Number(angle)},
      `绕世界方向 ${axis === "custom" ? direction.join(", ") : axis.toUpperCase()} 旋转 ${angle}°`);
  }}>
    <fieldset disabled={busy || !canEdit}>
      <label>旋转对象<select value={target} onChange={event => setTarget(event.target.value)}>
        <option value="selection">当前选区（{frame.selection.length} 项）</option>
        <option value="scene">整个场景</option>
        {entities.map(e => <option key={e.id} value={"id:" + e.id}>{e.id}{e.kind === "assembly" ? "（装配）" : ""}</option>)}
      </select></label>
      <fieldset><legend>枢轴点（世界坐标，米）</legend>
        <div className="offsets">{["X", "Y", "Z"].map((name, i) => <label key={name}>{name}
          <input aria-label={`枢轴 ${name}（米）`} type="number" step="any" required value={pivot[i]}
            onChange={event => setPivot(pivot.map((v, j) => i === j ? event.target.value : v))}/>
        </label>)}</div>
      </fieldset>
      <label>世界旋转轴<select value={axis} onChange={event => setAxis(event.target.value)}>
        {["x", "y", "z"].map(a => <option key={a} value={a}>{a.toUpperCase()}</option>)}
        <option value="custom">自定义方向</option>
      </select></label>
      {axis === "custom" && <fieldset><legend>轴方向向量</legend>
        <div className="offsets">{["X", "Y", "Z"].map((name, i) => <label key={name}>{name}
          <input aria-label={`轴方向 ${name}`} type="number" step="any" required value={direction[i]}
            onChange={event => setDirection(direction.map((v, j) => i === j ? event.target.value : v))}/>
        </label>)}</div>
      </fieldset>}
      <label>角度（°）<input type="number" step="any" required value={angle}
        onChange={event => setAngle(event.target.value)}/></label>
      <small>正角沿轴方向遵循右手定则。</small>
      <button type="submit" disabled={!valid}>绕枢轴旋转</button>
    </fieldset>
  </form>;
}

function OperationForm({ frame, snapshot, branch, step, canEdit, busy: writing, act, addModel, operation, schema }:
  Props & { operation: Exclude<Operation, PartOperation | "geometry-rotate" | "geometry-edit-parametric-parts">; schema: Record<string, Property> }) {
  const entities = frame.entities ?? [];
  const generating = operation === "geometry-create-plate" || operation === "generate_chair_asset";
  const editing = operation === "geometry-edit-plate-hole";
  const exporting = operation === "model-export-geometry";
  const reparenting = operation === "geometry-reparent-entity";
  const [entityId, setEntityId] = useState(frame.selection[0] ?? (exporting ? "" : entities[0]?.id ?? ""));
  const [partId, setPartId] = useState("");
  const [newId, setNewId] = useState("");
  const [parent, setParent] = useState("");
  const [mode, setMode] = useState(String(schema.mode?.default ?? ""));
  const [surface, setSurface] = useState(String(schema.surface?.default ?? ""));
  const [keepWorld, setKeepWorld] = useState(schema.keep_world?.default === true);
  const [editedLengths, setEditedLengths] = useState<Record<string, string>>({});
  const [editedCenter, setEditedCenter] = useState<Record<number, string>>({});
  const [saved, setSaved] = useState<{ assetRef: string; hole?: Hole } | null>(null);
  const [preview, setPreview] = useState<(Preview & { traceId: string }) | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const envelope = { session_id: snapshot.state.session_id, branch };
  const selected = entities.find(e => e.id === entityId);
  const exportParts = exporting && selected?.part_ids && !entities.some(node => node.parent_id === entityId)
    ? selected.part_ids : [];
  const assetRef = selected?.geometry_ref;
  const hole = saved?.assetRef === assetRef ? saved?.hole : undefined;
  const savedLengths: Record<string, number | undefined> = { width_m: hole?.width_m, depth_m: hole?.depth_m };
  const values = Object.fromEntries(Object.entries(schema).filter(([key]) => key in lengths)
    .map(([key, prop]) => [key, editedLengths[key] ?? String(savedLengths[key] ?? prop.default ?? "")]));
  const center = [0, 1].map(axis => editedCenter[axis] ?? String(hole?.center_m[axis] ?? ""));
  const readingHole = editing && !!assetRef && saved?.assetRef !== assetRef;
  useEffect(() => {
    if (!editing || !assetRef) return;
    let active = true;
    callTool<{recipe?: {hole?: Hole}}>("read_geometry_asset", {asset_ref: assetRef},
      {session_id: snapshot.state.session_id, backgroundSync: true})
      .then(({result}) => {
        if (active) setSaved({ assetRef, hole: result.recipe?.hole });
      }).catch(reason => {
        if (active) {
          setSaved({ assetRef });
          setError(String(reason));
        }
      });
    return () => { active = false; };
  }, [editing, assetRef, snapshot.state.session_id]);
  async function run(confirm: boolean) {
    setError(""); setMessage(""); setBusy(true);
    try {
      const args: Args = Object.fromEntries(Object.entries(values)
        .filter(([, value]) => value.trim() !== "").map(([key, value]) => [key, Number(value)]));
      if (generating) {
        await addModel(operation, args, newId.trim(), operations[operation]);
      } else if (exporting) {
        const {result} = await callTool<{content_base64: string; triangle_count: number}>(
          operation, {branch, step, mode, surface, ...(entityId ? {entity_ids: [entityId]} : {}),
            ...(partId && exportParts.includes(partId) ? {part_ids: [partId]} : {})}, envelope, 300000);
        downloadMesh(result.content_base64, `angrid-${branch}-${step}.glb`);
        setMessage(`已导出 ${result.triangle_count} 个三角形`);
      } else if (editing) {
        if (center.some(value => value !== "")) {
          if (center.some(value => value === "")) throw new Error("请完整填写孔心的 X、Y 坐标");
          args.center_m = center.map(Number);
        }
        args.entity_id = entityId;
        if (confirm && preview) await act(operation, {...args, base_version: frame.version,
          preview_ref: preview.preview_ref}, "提交平板通孔", preview.traceId);
        else {
          const traceId = crypto.randomUUID();
          const {result} = await callTool<Preview>("geometry-preview-plate-hole", {...args, branch, step},
            { ...envelope, traceId }, 300000);
          setPreview({ ...result, traceId });
        }
      } else if (reparenting) {
        await act(operation, {base_version: frame.version, entity_id: entityId, keep_world: keepWorld,
          ...(parent ? {parent_id: parent} : {})}, "更改父部件");
      } else {
        await act("geometry-create-assembly", {base_version: frame.version, entity_id: newId.trim(),
          ...(parent ? {parent_id: parent} : {})}, "创建装配");
      }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    } finally { setBusy(false); }
  }
  const parentOptions = entities.filter(e => !reparenting || e.id !== entityId);
  return <form className="model-import" onSubmit={event => {event.preventDefault(); void run(false);}}>
    <fieldset disabled={busy || writing || (!exporting && !canEdit)}>
      {generating || operation === "geometry-create-assembly" ? <label>新实体 ID
        <input required value={newId} onChange={event => setNewId(event.target.value)}/></label>
        : <label>目标实体<select required={!exporting} value={entityId} onChange={event => {
          setEntityId(event.target.value); setPartId(""); setPreview(null); setEditedCenter({}); setEditedLengths({});
          setError(""); setMessage("");
        }}>
          <option value="">{exporting ? "整个场景" : "选择实体"}</option>
          {entities.map(e => <option key={e.id} value={e.id}>{e.id}</option>)}
        </select></label>}
      {(reparenting || operation === "geometry-create-assembly") && <>
        <label>父部件<select value={parent} onChange={event => setParent(event.target.value)}>
          <option value="">世界根节点</option>{parentOptions.map(e => <option key={e.id}>{e.id}</option>)}
        </select></label>
        {reparenting && <label><input type="checkbox" checked={keepWorld}
          onChange={event => setKeepWorld(event.target.checked)}/>保持世界位置</label>}
      </>}
      {(generating || editing) && Object.entries(values).map(([key, value]) => <label key={key}>
        {lengths[key]}（米）<input type="number" step="any" min={schema[key]?.minimum ?? 0}
          required={generating || key === "width_m"} value={value} onChange={event => {
            const value = event.target.value;
            setEditedLengths(previous => ({ ...previous, [key]: value })); setPreview(null);
          }}/></label>)}
      {editing && center.map((value, i) => <label key={i}>孔心 {"XY"[i]}（局部米）
        <input type="number" step="any" value={value} onChange={event => {
          const value = event.target.value;
          setEditedCenter(previous => ({ ...previous, [i]: value })); setPreview(null);
        }}/></label>)}
      {editing && <small>孔心两项均留空时，新孔位于板中心，调整已有孔时保留原孔心。</small>}
      {exporting && <>
        {exportParts.length > 0 && <label>只导出部件<select value={partId} onChange={event => setPartId(event.target.value)}>
          <option value="">全部部件</option>
          {exportParts.map(id => <option key={id} value={id}>{id}</option>)}
        </select></label>}
        <label>部件处理<select value={mode} onChange={event => setMode(event.target.value)}>
          {schema.mode.enum?.map(id => <option key={id} value={id}>{exportLabels[id] ?? id}</option>)}
        </select></label>
        <label>表面依据<select value={surface} onChange={event => {
          setSurface(event.target.value);
          if (event.target.value === "source") setMode("parts");
        }}>
          {schema.surface.enum?.map(id => <option key={id} value={id}>{exportLabels[id] ?? id}</option>)}
        </select></label>
        {surface === "source" && mode === "assembly" && <small>源面并集限单个部件。导出多个部件时，请选“保留独立部件”。</small>}
      </>}
      <button type="submit" disabled={readingHole}>{editing ? "预览通孔" : exporting ? "下载 GLB" : operations[operation]}</button>
      {editing && preview && <><PlatePreview plate={preview.plate_bounds_m} hole={preview.hole_bounds_m}/>
        <button type="button" onClick={() => void run(true)}>提交预览</button></>}
    </fieldset>
    {error && <p role="alert">{error}</p>}{message && <output>{message}</output>}
  </form>;
}
