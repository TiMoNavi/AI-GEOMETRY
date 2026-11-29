import { useState, type ReactNode } from "react";
import { callTool, type Snapshot } from "../../api/session";
import { useToolCatalog, type ToolDefinition, type ToolProperty } from "./toolCatalog";
import type { Frame } from "../../model/replay";

type Args = Record<string, unknown>;
export type WriteTool = (tool: string, args: Args, message?: string, traceId?: string,
  version?: number) => Promise<{result: unknown}>;

function initialValue(property: ToolProperty): unknown {
  if (property.default !== undefined) return property.default;
  if (property.enum?.length) return property.enum[0];
  if (property.type === "boolean") return false;
  if (property.type === "object") return {};
  return undefined;
}

const fieldNames: Record<string, string> = {
  entity_id: "场景实体", entity_ids: "场景实体", ids: "场景实体", part_id: "部件 ID", part_ids: "部件 ID",
  point_m: "测量点（米）", plane_point_m: "平面上一点（米）", center_m: "中心点（米）", pivot_m: "旋转枢轴（米）",
  plane_normal: "平面法向量", normal: "法向量", delta: "位移量", angle_deg: "角度（°）", axis: "旋转轴",
  depth: "细分深度", morton: "格地址（Morton）", step: "历史步骤", branch: "分支", unit: "单位",
  voxel_size_m: "体素格宽（米）", cell_size_m: "计算格宽（米）", target_cell_size_m: "目标格宽（米）",
  source_path: "模型文件路径", output_path: "输出路径", name: "名称", query: "查询内容", limit: "结果数量上限",
  mode: "模式", surface: "表面依据", include_interior: "包含内部格", exact: "精确测量", offset_m: "偏移量（米）",
  translation_m: "平移量（米）", rotation_deg: "旋转角度（°）", expected_revision: "预期工程版本",
  call_id: "调用编号", session_id: "会话编号", source_message: "操作说明",
};

function fieldTitle(name: string, property: ToolProperty) {
  return property.title ?? fieldNames[name] ?? name.replaceAll("_", " ");
}

function setPath(value: Args, path: string[], next: unknown): Args {
  const [head, ...tail] = path;
  if (!head) return value;
  const existing = value[head];
  return {...value, [head]: tail.length
    ? setPath(existing && typeof existing === "object" && !Array.isArray(existing) ? existing as Args : {}, tail, next)
    : next};
}

function readPath(value: Args, path: string[]): unknown {
  return path.reduce<unknown>((current, key) => current && typeof current === "object"
    ? (current as Args)[key] : undefined, value);
}

function toArguments(schema: ToolProperty, value: unknown): unknown {
  if (value === undefined) return undefined;
  if (schema.type === "object" && value && typeof value === "object" && !Array.isArray(value)) {
    const object = value as Args;
    return Object.fromEntries(Object.entries(schema.properties ?? {}).flatMap(([key, child]) => {
      const entry = toArguments(child, object[key]);
      return entry === undefined ? [] : [[key, entry]];
    }));
  }
  if (schema.type === "object" && typeof value === "string") {
    if (!value.trim()) return undefined;
    const parsed: unknown = JSON.parse(value);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) throw new Error("对象参数需要 JSON 对象");
    return parsed;
  }
  if (schema.type === "array") {
    let entries: unknown[];
    if (typeof value === "string") {
      const trimmed = value.trim();
      if (!trimmed) return undefined;
      if (trimmed.startsWith("[")) {
        const parsed: unknown = JSON.parse(trimmed);
        if (!Array.isArray(parsed)) throw new Error("数组参数需要 JSON 数组");
        entries = parsed;
      } else entries = trimmed.split(",").map(part => part.trim()).filter(Boolean);
    } else if (Array.isArray(value)) entries = value;
    else throw new Error("数组参数格式无效");
    if (schema.minItems !== undefined && entries.length < schema.minItems)
      throw new Error(`至少需要填写 ${schema.minItems} 项`);
    if (schema.maxItems !== undefined && entries.length > schema.maxItems)
      throw new Error(`最多可填写 ${schema.maxItems} 项`);
    const converted = entries.map(entry => toArguments(schema.items ?? {type: "string"}, entry));
    if (converted.some(entry => entry === undefined)) throw new Error("数组中的每个值都需要填写");
    return converted;
  }
  if (schema.type === "number" || schema.type === "integer") {
    if (typeof value === "number") return value;
    if (typeof value !== "string" || value.trim() === "") return undefined;
    const number = Number(value);
    if (!Number.isFinite(number) || (schema.type === "integer" && !Number.isInteger(number)))
      throw new Error("请输入有效的" + (schema.type === "integer" ? "整数" : "数字"));
    if (schema.minimum !== undefined && number < schema.minimum)
      throw new Error(`数值不能小于 ${schema.minimum}`);
    if (schema.exclusiveMinimum !== undefined && number <= schema.exclusiveMinimum)
      throw new Error(`数值必须大于 ${schema.exclusiveMinimum}`);
    if (schema.maximum !== undefined && number > schema.maximum)
      throw new Error(`数值不能大于 ${schema.maximum}`);
    if (schema.exclusiveMaximum !== undefined && number >= schema.exclusiveMaximum)
      throw new Error(`数值必须小于 ${schema.exclusiveMaximum}`);
    return number;
  }
  if (schema.type === "string" && typeof value === "string") {
    if (schema.minLength !== undefined && value.length < schema.minLength)
      throw new Error(`至少填写 ${schema.minLength} 个字符`);
    if (schema.maxLength !== undefined && value.length > schema.maxLength)
      throw new Error(`最多填写 ${schema.maxLength} 个字符`);
    if (schema.pattern && !new RegExp(schema.pattern).test(value)) throw new Error("文本格式不符合要求");
  }
  return value;
}

function nestedRequired(schema: ToolProperty, value: unknown, path: string): string[] {
  if (schema.type === "object" && schema.properties && value && typeof value === "object" && !Array.isArray(value)) {
    const object = value as Args;
    const missing = (schema.required ?? []).filter(key => !(key in object)).map(key => `${path}.${key}`);
    return Object.entries(schema.properties).flatMap(([key, child]) => object[key] === undefined
      ? [] : nestedRequired(child, object[key], `${path}.${key}`)).concat(missing);
  }
  if (schema.type === "array" && schema.items && Array.isArray(value))
    return value.flatMap((entry, index) => nestedRequired(schema.items!, entry, `${path}[${index}]`));
  return [];
}

function SchemaField({name, path, property, value, required, disabled, onChange, frame}: {
  name: string; path: string[]; property: ToolProperty; value: unknown; required: boolean;
  disabled: boolean; onChange: (path: string[], value: unknown) => void; frame: Frame;
}): ReactNode {
  const label = fieldTitle(name, property);
  const description = property.description;
  if (property.type === "object" && property.properties) return <fieldset className="tool-object-field" key={path.join(".")}>
    <legend>{label}</legend>
    {description && <small>{description}</small>}
    {Object.entries(property.properties).map(([key, child]) => <SchemaField key={key} name={key}
      path={[...path, key]} property={child} value={(value as Args | undefined)?.[key]}
      required={property.required?.includes(key) ?? false} disabled={disabled} onChange={onChange} frame={frame}/>
    )}
  </fieldset>;

  if (property.type === "boolean") return <label className="tool-field tool-checkbox" key={path.join(".")}>
    <span>{label}</span><input type="checkbox" checked={value === true} disabled={disabled}
      onChange={event => onChange(path, event.target.checked)}/>{description && <small>{description}</small>}
  </label>;

  if (property.enum?.length) {
    if (property.type === "array") return <label className="tool-field" key={path.join(".")}>
      <span>{label}{required && " · 必填"}</span><select multiple disabled={disabled}
        value={Array.isArray(value) ? value.map(String) : []}
        onChange={event => onChange(path, Array.from(event.target.selectedOptions, option => option.value))}>
        {property.enum.map(option => <option key={option} value={option}>{option}</option>)}
      </select>{description && <small>{description}</small>}
    </label>;
    return <label className="tool-field" key={path.join(".")}>
      <span>{label}{required && " · 必填"}</span><select disabled={disabled}
        value={String(value ?? property.default ?? (required ? initialValue(property) : "") ?? "")}
        onChange={event => onChange(path, event.target.value)}>
        {!required && <option value="">不指定</option>}
        {property.enum.map(option => <option key={option} value={option}>{option}</option>)}
      </select>{description && <small>{description}</small>}
    </label>;
  }

  if (property.type === "array") {
    const itemType = property.items?.type;
    const entityList = itemType === "string" && (name === "ids" || name === "entity_ids");
    const vectorSize = itemType === "number" && property.minItems === property.maxItems
      && (property.minItems === 2 || property.minItems === 3) ? property.minItems : undefined;
    const nestedArray = itemType === "array" || itemType === "object";
    const selected = Array.isArray(value) ? value.map(String) : [];
    const vector = Array.isArray(value) ? value.map(String)
      : typeof value === "string" ? value.split(",").map(part => part.trim()) : [];
    if (vectorSize) return <fieldset className="tool-vector-field" key={path.join(".")}>
      <legend>{label}{required && " · 必填"}</legend>
      <div className="tool-vector-inputs" style={{gridTemplateColumns: `repeat(${vectorSize}, minmax(0, 1fr))`}}>
        {["X", "Y", "Z"].slice(0, vectorSize).map((axis, index) => <label key={axis}>{axis}
          <input type="number" step="any" min={property.items?.minimum}
            required={required} disabled={disabled} value={vector[index] ?? ""}
            onChange={event => {
              const next = [...vector];
              next[index] = event.target.value;
              onChange(path, next);
            }}/>
        </label>)}
      </div>
      {description && <small>{description}</small>}
    </fieldset>;
    return <label className="tool-field" key={path.join(".")}>
      <span>{entityList ? "场景实体（可多选）" : label}{required && " · 必填"}</span>
      {entityList && (frame.entities?.length ?? 0) > 0
        ? <select multiple disabled={disabled} value={selected}
          onChange={event => onChange(path, Array.from(event.target.selectedOptions, option => option.value))}>
          {frame.entities?.map(entity => <option key={entity.id} value={entity.id}>{entity.id}</option>)}
        </select>
        : nestedArray
        ? <textarea spellCheck={false} required={required} disabled={disabled}
          value={value === undefined ? "" : typeof value === "string" ? value : JSON.stringify(value, null, 2)}
          placeholder='填写 JSON 数组，例如 [[0, 0], [1, 1]]'
          onChange={event => onChange(path, event.target.value)}/>
        : <input type="text" required={required} disabled={disabled}
          value={Array.isArray(value) ? value.join(", ") : ""}
          placeholder={itemType === "number" ? "以逗号分隔数字" : "以逗号分隔项目"}
          onChange={event => onChange(path, event.target.value)}/>}
      {description && <small>{description}</small>}
    </label>;
  }

  if (property.type === "object") return <label className="tool-field" key={path.join(".")}>
    <span>{label}{required && " · 必填"}</span><textarea spellCheck={false} required={required} disabled={disabled}
      value={value === undefined ? "" : typeof value === "string" ? value : JSON.stringify(value, null, 2)}
      placeholder="填写 JSON 对象" onChange={event => onChange(path, event.target.value)}/>
    {description && <small>{description}</small>}
  </label>;

  const numeric = property.type === "number" || property.type === "integer";
  return <label className="tool-field" key={path.join(".")}>
    <span>{label}{required && " · 必填"}</span><input type={numeric ? "number" : "text"}
      step={property.type === "integer" ? 1 : "any"}
      min={property.minimum ?? (property.exclusiveMinimum === undefined ? undefined : property.exclusiveMinimum)}
      max={property.maximum ?? (property.exclusiveMaximum === undefined ? undefined : property.exclusiveMaximum)}
      minLength={property.minLength} maxLength={property.maxLength} pattern={property.pattern}
      required={required} disabled={disabled}
      value={value === undefined ? "" : String(value)}
      onChange={event => onChange(path, numeric ? event.target.value : event.target.value)}/>
    {description && <small>{description}</small>}
  </label>;
}

export default function CatalogConsole({snapshot, branch, step, canEdit, writeTool, frame}: {
  snapshot: Snapshot; branch: string; step: number; canEdit: boolean; writeTool: WriteTool; frame: Frame;
}) {
  const {tools, error: loadError} = useToolCatalog();
  const [name, setName] = useState("query_entity_bounds");
  const [values, setValues] = useState<Args>({});
  const [result, setResult] = useState("");
  const [error, setError] = useState("");
  const [running, setRunning] = useState(false);
  const tool = tools.get(name);
  const read = tool?.annotations.readOnlyHint;
  const contextual = read || name === "set_region_focus";
  function change(path: string[], value: unknown) {
    setValues(current => setPath(current, path, value));
  }
  async function submit() {
    if (!tool || running || (!read && !canEdit)) return;
    setError("");
    setResult("");
    setRunning(true);
    try {
      const args = Object.fromEntries(Object.entries(tool.inputSchema.properties).flatMap(([key, property]) => {
        if (key === "base_version" || (contextual && (key === "step" || key === "branch"))) return [];
        const value = toArguments(property, values[key] ?? (tool.inputSchema.required.includes(key) ? initialValue(property) : undefined));
        return value === undefined ? [] : [[key, value]];
      }));
      const missing = tool.inputSchema.required.filter(key => key !== "base_version" && !(contextual && (key === "step" || key === "branch"))
        && !(key in args)).concat(Object.entries(tool.inputSchema.properties).flatMap(([key, property]) =>
          key in args ? nestedRequired(property, args[key], key) : []));
      if (missing.length) throw new Error("请填写必填项 " + missing.join("、"));
      const props = tool.inputSchema.properties;
      if ("base_version" in props) args.base_version = snapshot.state.world_version;
      if (read || name === "set_region_focus") {
        if ("step" in props) args.step ??= step;
        if ("branch" in props) args.branch ??= branch;
      }
      const message = "从工作台工具目录执行 " + (tool.title ?? name);
      const reply = read
        ? await callTool(name, args, {session_id: snapshot.state.session_id, tool_version: tool.tool_version,
            source_message: message}, 300000)
        : await writeTool(name, args, message, undefined, tool.tool_version);
      setResult(JSON.stringify(reply.result, null, 2));
    } catch (e) { setError(String(e)); }
    finally { setRunning(false); }
  }
  function download() {
    const url = URL.createObjectURL(new Blob([result], {type: "application/json"}));
    const link = document.createElement("a");
    link.href = url;
    link.download = name + ".json";
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  return <section className="catalog-console" aria-label="工具目录与调用">
    <form className="tool-call-form" onSubmit={event => { event.preventDefault(); void submit(); }}>
    <label className="tool-field">公开工具<select value={name} disabled={running} onChange={e => {
      setName(e.target.value); setValues({}); setError(""); setResult("");
    }}>{Array.from(tools.values(), tool => <option value={tool.name} key={tool.name}>{tool.title ?? tool.name}</option>)}</select></label>
    {tool && <><p className="tool-description">{tool.description}</p>
      <details className="tool-schema"><summary>参数说明</summary><pre>{JSON.stringify(tool.inputSchema, null, 2)}</pre></details>
      <div className="tool-fields">{Object.entries(tool.inputSchema.properties).map(([key, property]) => {
        if (key === "base_version" || (contextual && (key === "branch" || key === "step"))) return null;
        return <SchemaField key={key} name={key} path={[key]} property={property} value={readPath(values, [key])}
          required={tool.inputSchema.required.includes(key)} disabled={running || (!read && !canEdit)}
          onChange={change} frame={frame}/>;
      })}</div>
      <button className="tool-submit" type="submit" disabled={running || (!read && !canEdit)}>
        {running ? "执行中…" : read ? "执行查询" : "提交操作"}</button>
    </>}
    </form>
    {(error || loadError) && <p role="alert">{error || loadError}</p>}
    {result && <><pre aria-label="工具回执">{result.slice(0, 12000)}</pre>{result.length > 12000 &&
      <button onClick={download}>下载完整 JSON 回执</button>}</>}
  </section>;
}
