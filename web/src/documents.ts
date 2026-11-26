export interface WorkspaceDocument {
  id: string;
  name: string;
}

// Each tab opens one document. Navigating to another starts a new page, so even
// pending retries from the old editor remain bound to their original document.
const requestedId = new URL(window.location.href).searchParams.get("document");
export const documentId = requestedId ?? "default";
const libraryUrl = "/api/documents";

export function documentToolsUrl() {
  if (requestedId === null) return "/api/tools/call";
  if (!documentId || documentId === "." || documentId === "..") throw new Error("文档地址无效。");
  return `${libraryUrl}/${encodeURIComponent(documentId)}/tools/call`;
}

export function openDocumentUrl(id: string) {
  const url = new URL(window.location.href);
  url.searchParams.set("document", id);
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

export async function listDocuments(): Promise<WorkspaceDocument[] | null> {
  const response = await fetch(libraryUrl, { cache: "no-store" });
  if (response.status === 404) return null; // Earlier services expose only /api/tools.
  return (await readResponse<{ documents: WorkspaceDocument[] }>(response)).documents;
}

export async function createDocument(name: string): Promise<WorkspaceDocument> {
  const response = await fetch(libraryUrl, {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({name}),
  });
  return (await readResponse<{ document: WorkspaceDocument }>(response)).document;
}

export async function importDocument(file: File): Promise<WorkspaceDocument> {
  const response = await fetch(`${libraryUrl}/import`, {
    method: "POST", headers: {"Content-Type": "application/octet-stream"}, body: file,
  });
  return (await readResponse<{ document: WorkspaceDocument }>(response)).document;
}
