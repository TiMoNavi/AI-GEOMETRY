import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import { documentToolsUrl, invalidProjectPath } from "../../api/documents";

export interface ToolProperty {
  type: string;
  title?: string;
  description?: string;
  default?: string | number | boolean;
  enum?: string[];
  minimum?: number;
  exclusiveMinimum?: number;
  maximum?: number;
  exclusiveMaximum?: number;
  minLength?: number;
  maxLength?: number;
  pattern?: string;
  minItems?: number;
  maxItems?: number;
  items?: ToolProperty;
  properties?: Record<string, ToolProperty>;
  required?: string[];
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
  const suffix = " [非八叉树]";
  return tool?.octree_usage === "none" && !label.endsWith(suffix) ? label + suffix : label;
}

export const operationTitles: Record<string, string> = {
  state_read: "读取世界状态",
  history_read: "读取操作历史",
  search_tools: "搜索几何工具",
  describe_tool: "查看工具参数",
  read_mcp_resource: "阅读几何工作流",
  list_geometry_parts: "列出几何部件",
  import_model: "导入模型",
  instantiate_geometry_asset: "实例化几何资产",
  "geometry-observe-cells": "观察立方格",
  "geometry-read-cell-surface": "读取叶格表面",
  "geometry-refine-region": "递归细化区域",
  "geometry-measure-section": "测量截面",
  "geometry-match-section-contours": "配准截面轮廓",
  "model-prepare-surface-index": "补建表面坐标索引",
  "geometry-measure-projection": "测量投影",
  "geometry-measure-projection-distance": "测量投影距离",
  "geometry-query-projection-containment": "检查投影包含",
  "query_entity_relation": "检查实体关系",
  query_entity_bounds: "读取实体范围",
  analyze_geometry_components: "分析连通部件",
  "geometry-preview-split-components": "预览连通拆件",
  "geometry-split-components": "按连通性拆件",
  "motion-check-rotation": "检查连续旋转",
  "motion-check-translation": "检查连续平移",
  "model-export-geometry": "导出几何模型",
};

export function operationTitle(tools: Map<string, ToolDefinition>, id: string, label?: string): string {
  return operationTitles[id] ?? toolTitle(tools, id, label);
}
