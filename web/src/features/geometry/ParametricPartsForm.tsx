import { useEffect, useState, type FormEvent } from "react";
import type { Frame } from "../../model/replay";
import { callTool, type Snapshot, type ToolAction } from "../../api/session";

interface Recipe {
  binding: Record<string, unknown>;
  width_m: number;
  profile_mode: "source" | "circle";
}

interface Props {
  frame: Frame;
  snapshot: Snapshot;
  busy: boolean;
  canEdit: boolean;
  act: (tool: ToolAction, args: Record<string, unknown>, message?: string, traceId?: string) => Promise<void>;
}

export default function ParametricPartsForm({ frame, snapshot, busy, canEdit, act }: Props) {
  const targets = (frame.entities ?? []).filter(item => item.geometry_ref);
  const [choice, setChoice] = useState(frame.selection[0] ?? "");
  const target = targets.find(item => item.id === choice) ?? targets[0];
  const ref = target?.geometry_ref;
  const [recipe, setRecipe] = useState<Recipe | null>(null);
  const [loaded, setLoaded] = useState("");
  const [width, setWidth] = useState("");
  const [mode, setMode] = useState("source");
  const [binding, setBinding] = useState("");
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    setLoaded(""); setError(""); setBinding("");
    if (ref) void callTool<{parametric_parts?: Recipe}>("read_geometry_asset", { asset_ref: ref },
      { session_id: snapshot.state.session_id, source_message: "读取当前部件的参数绑定" }, 120000)
      .then(({ result }) => {
        if (!active) return;
        const saved = result.parametric_parts;
        setRecipe(saved ?? null); setWidth(saved ? String(saved.width_m) : "");
        setMode(saved?.profile_mode ?? "source"); setLoaded(ref);
      }).catch(reason => { if (active) setError(String(reason)); });
    return () => { active = false; };
  }, [ref, snapshot.state.session_id]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!target || loaded !== ref || !canEdit || busy) return;
    setError("");
    const args: Record<string, unknown> = { base_version: frame.version, entity_id: target.id,
      width_m: Number(width), profile_mode: mode };
    if (!recipe) {
      try { args.binding = JSON.parse(binding); }
      catch { setError("请填写有效的 JSON 部件绑定。"); return; }
    }
    await act("geometry-edit-parametric-parts", args,
      `将 ${target.id} 的宽度改为 ${width} m，使用${mode === "circle" ? "等面积圆形" : "源"}轮廓`);
  }
  if (!target) return <p>请先加入含部件的几何实体。</p>;
  return <form className="model-import" onSubmit={submit}>
    <label>参数化实体<select value={target.id} disabled={busy} onChange={e => setChoice(e.target.value)}>
      {targets.map(item => <option key={item.id}>{item.id}</option>)}</select></label>
    <fieldset disabled={!canEdit || busy || loaded !== ref}>
      <label>基准间宽度（米）<input required type="number" step="any" value={width}
        onChange={e => setWidth(e.target.value)}/></label>
      <label>轮廓<select value={mode} onChange={e => setMode(e.target.value)}>
        <option value="source">源轮廓</option><option value="circle">等面积圆形</option>
      </select></label>
      {loaded === ref && (recipe
        ? <details><summary>查看已保存的部件绑定</summary><pre>{JSON.stringify(recipe.binding, null, 2)}</pre></details>
        : <label>首次部件绑定（JSON）<textarea required rows={6} value={binding}
          onChange={e => setBinding(e.target.value)}/></label>)}
      <button type="submit" disabled={Number(width) <= 0 ||
        (recipe?.width_m === Number(width) && recipe.profile_mode === mode)}>应用参数</button>
    </fieldset>
    {error && <p role="alert">{error}</p>}
  </form>;
}
