export interface WorkspaceDocument {
  id: string;
  name: string;
}

export interface DocumentLibrary {
  documents: WorkspaceDocument[];
  project_directory?: string | null;
  default_document_path?: string | null;
}

// Each tab opens one document. Navigating to another starts a new page, so even
// pending retries from the old editor remain bound to their original document.
const pageUrl = new URL(window.location.href);
const pathDocument = pageUrl.pathname.match(/^\/project\/(default|[0-9a-f]{32})\/?$/)?.[1] ?? null;
export const invalidProjectPath = pageUrl.pathname.startsWith("/project/") && pathDocument === null;
const requestedId = pathDocument ?? pageUrl.searchParams.get("document");
export const isLibraryPage = pageUrl.pathname === "/" && requestedId === null;
export const documentId = invalidProjectPath ? "" : requestedId ?? "default";
export const editorOwnerId = crypto.randomUUID();
const libraryUrl = "/api/documents";

export function documentToolsUrl() {
  if (requestedId === null) return "/api/tools/call";
  if (!documentId || documentId === "." || documentId === "..") throw new Error("文档地址无效。");
  return `${libraryUrl}/${encodeURIComponent(documentId)}/tools/call`;
}

export function documentLeaseUrl() {
  return `${libraryUrl}/${encodeURIComponent(documentId)}/lease`;
}

export function documentAgentUrl(action = "") {
  const suffix = action ? `/${encodeURIComponent(action)}` : "";
  return `${libraryUrl}/${encodeURIComponent(documentId)}/agent${suffix}`;
}

export function openDocumentUrl(id: string) {
  const url = new URL(window.location.href);
  url.pathname = `/project/${encodeURIComponent(id)}/`;
  url.search = "";
  return url.href;
}

export function downloadDocumentUrl(id: string) {
  return `${libraryUrl}/${encodeURIComponent(id)}/file`;
}

async function readResponse<T>(response: Response): Promise<T> {
  if (!response.headers.get("Content-Type")?.includes("application/json")) {
    throw new Error(`无法读取工作台文件服务的响应（HTTP ${response.status}）。`);
  }
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || `文件请求失败（HTTP ${response.status}）。`);
  return result;
}

export async function listDocuments(): Promise<DocumentLibrary | null> {
  const response = await fetch(libraryUrl, { cache: "no-store" });
  if (response.status === 404) return null; // Earlier services expose only /api/tools.
  return readResponse<DocumentLibrary>(response);
}

export interface TaskSource {
  task_statement: string;
  task_constraints?: string;
  solution_guidance?: string;
  task_attachments?: { name: string; data_url: string }[];
}

export interface TaskBrief {
  tasks: string[];
  constraints: string[];
  inputs: string[];
  unknowns: string[];
  deliverables: string[];
  steps: string[];
}

export interface TaskBriefState {
  status: "none" | "running" | "ready" | "failed";
  brief_version?: number;
  created_at?: number;
  task_statement?: string;
  task_constraints?: string;
  original_constraints?: string;
  solution_guidance?: string;
  clarifications?: { version: number; text: string }[];
  brief_history?: { brief_version: number; created_at: number; status: string; brief?: TaskBrief | null; error?: string | null }[];
  planning_scene?: {
    branch: string;
    step: number;
    entity_count: number;
    models: { name: string; entity_ids: string[]; status?: string }[];
  } | null;
  attachment_names?: string[];
  brief?: TaskBrief | null;
  planning_progress?: {
    completed_segments: string[];
    partial_brief: Partial<TaskBrief>;
    requests: {
      context: { segment?: string };
      started_at: number;
      event: string;
      elapsed_ms: number;
      body_sent_ms: number | null;
      headers_ms: number | null;
      first_output_ms: number | null;
      last_output_ms: number | null;
      output_chars: number;
    }[];
  };
  error?: string | null;
}

const taskBriefUrl = `${libraryUrl}/${encodeURIComponent(documentId)}/task-brief`;

export async function getTaskBrief(): Promise<TaskBriefState> {
  const response = await fetch(taskBriefUrl, { cache: "no-store" });
  return readResponse<TaskBriefState>(response);
}

export type TaskBriefRequest = TaskSource | { clarification?: string; expected_version: number };

export async function submitTaskBrief(source?: TaskBriefRequest): Promise<TaskBriefState> {
  const response = await fetch(taskBriefUrl, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(source ?? {}),
  });
  return readResponse<TaskBriefState>(response);
}

export async function createDocument(name: string, source: TaskSource): Promise<WorkspaceDocument> {
  const response = await fetch(libraryUrl, {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({name, ...source}),
  });
  return (await readResponse<{ document: WorkspaceDocument }>(response)).document;
}

export async function importDocument(file: File): Promise<WorkspaceDocument> {
  const response = await fetch(`${libraryUrl}/import`, {
    method: "POST", headers: {"Content-Type": "application/octet-stream"}, body: file,
  });
  return (await readResponse<{ document: WorkspaceDocument }>(response)).document;
}
