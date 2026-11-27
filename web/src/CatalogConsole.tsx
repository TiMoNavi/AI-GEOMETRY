import { useState } from "react";
import { callTool, type Snapshot } from "./session";
import { useToolCatalog, type ToolDefinition } from "./toolCatalog";

type Args = Record<string, unknown>;
export type WriteTool = (tool: string, args: Args, message?: string, traceId?: string,
  version?: number) => Promise<{result: unknown}>;

function template(tool: ToolDefinition) {
  const args: Args = {};
  for (const name of tool.inputSchema.required) {
    if (name === "base_version" || ((tool.annotations.readOnlyHint || tool.name === "set_region_focus")
      && (name === "step" || name === "branch"))) continue;
    const input = tool.inputSchema.properties[name];
    args[name] = input.default ?? input.enum?.[0] ??
      ({ array: [], number: 0, integer: 0, object: {}, boolean: false } as Args)[input.type] ?? "";
  }
  return JSON.stringify(args, null, 2);
}

export default function CatalogConsole({snapshot, branch, step, canEdit, writeTool}: {
  snapshot: Snapshot; branch: string; step: number; canEdit: boolean; writeTool: WriteTool;
}) {
  const {tools, error: loadError} = useToolCatalog();
  const [name, setName] = useState("query_entity_bounds");
  const [draft, setDraft] = useState<string>();
  const [result, setResult] = useState("");
  const [error, setError] = useState("");
  const [running, setRunning] = useState(false);
  const tool = tools.get(name);
  const read = tool?.annotations.readOnlyHint;
  const argsText = draft ?? (tool ? template(tool) : "{}");
  async function submit() {
    if (!tool || running || (!read && !canEdit)) return;
    setError("");
    setResult("");
    setRunning(true);
    try {
      const args = JSON.parse(argsText);
      if (!args || typeof args !== "object" || Array.isArray(args)) throw new Error("输入参数应为 JSON 对象。");
      const props = tool.inputSchema.properties;
      if ("base_version" in props) args.base_version ??= snapshot.state.world_version;
      if (read || name === "set_region_focus") {
        if ("step" in props) args.step ??= step;
        if ("branch" in props) args.branch ??= branch;
      }
      const message = "从工作台工具目录执行 " + name;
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
  return <details className="catalog-console"><summary>工具目录与调用</summary>
    <label>公开工具<select value={name} disabled={running} onChange={e => {
      setName(e.target.value); setDraft(undefined); setError(""); setResult("");
    }}>{Array.from(tools.values(), t => <option value={t.name} key={t.name}>{t.title ?? t.name}</option>)}</select></label>
    {tool && <><small>{tool.description}</small>
      <details><summary>参数定义</summary><pre>{JSON.stringify(tool.inputSchema, null, 2)}</pre></details>
      <label>工具参数（JSON）<textarea spellCheck={false} value={argsText} onChange={e => setDraft(e.target.value)}/></label>
      <button onClick={submit} disabled={running || (!read && !canEdit)}>{running ? "执行中…" : read ? "执行查询" : "提交操作"}</button>
    </>}
    {(error || loadError) && <p role="alert">{error || loadError}</p>}
    {result && <><pre aria-label="工具回执">{result.slice(0, 12000)}</pre>{result.length > 12000 &&
      <button onClick={download}>下载完整 JSON 回执</button>}</>}
  </details>;
}
