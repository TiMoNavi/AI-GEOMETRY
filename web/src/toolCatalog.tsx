import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import { documentToolsUrl, invalidProjectPath } from "./documents";

export interface ToolProperty {
  type: string;
  default?: string | number | boolean;
  enum?: string[];
  minimum?: number;
  exclusiveMinimum?: number;
}

export interface ToolDefinition {
  name: string;
  description: string;
  effect: string;
  tool_version: number;
  annotations: { readOnlyHint: boolean };
  title?: string;
  octree_usage?: "used" | "conditional" | "none" | "unclassified";
  inputSchema: { properties: Record<string, ToolProperty>; required: string[] };
}

const Catalog = createContext<{ tools: Map<string, ToolDefinition>; error: string }>({
  tools: new Map(), error: "",
});

export function ToolCatalogProvider({ children }: { children: ReactNode }) {
  const [catalog, setCatalog] = useState(() => ({ tools: new Map<string, ToolDefinition>(), error: "" }));
  useEffect(() => {
    if (invalidProjectPath) return;
    const cancel = new AbortController();
    let retry: number;
    async function load() {
      try {
        const response = await fetch(documentToolsUrl().replace(/\/call$/, ""), { signal: cancel.signal });
        if (!response.ok) throw new Error("工具目录读取失败");
        const data: { tools: ToolDefinition[] } = await response.json();
        if (!cancel.signal.aborted) setCatalog({ tools: new Map(data.tools.map(t => [t.name, t])), error: "" });
      } catch (reason) {
        if (cancel.signal.aborted) return;
        setCatalog(previous => ({ ...previous, error: String(reason) }));
        retry = window.setTimeout(load, 5000);
      }
    }
    void load();
    return () => { cancel.abort(); window.clearTimeout(retry); };
  }, []);
  return <Catalog.Provider value={catalog}>{children}</Catalog.Provider>;
}

export function useToolCatalog() {
  return useContext(Catalog);
}

export function toolTitle(tools: Map<string, ToolDefinition>, id: string, label?: string): string {
  const tool = tools.get(id);
  if (label === undefined) return tool?.title ?? id;
  return tool?.octree_usage === "none" ? label + " [非八叉树]" : label;
}
