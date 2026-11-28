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
