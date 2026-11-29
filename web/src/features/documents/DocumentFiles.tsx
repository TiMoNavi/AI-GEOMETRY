import { useCallback, useEffect, useRef, useState } from "react";
import { ArrowDown, Box, Boxes, Database, Download, ExternalLink, FileBox, FolderOpen, HardDrive, Paperclip, Plus, Search, Upload, X } from "lucide-react";
import { createDocument, documentId, downloadDocumentUrl, importDocument, listDocuments, openDocumentUrl,
  type DocumentLibrary, type WorkspaceDocument } from "../../api/documents";
import { syncWhileOpen } from "../../api/workspaceSync";
import { GradientText } from "../../components/ui/gradient-text";
import "./documentFiles.css";

const attachmentTypes: Record<string, string> = {
  glb: "model/gltf-binary", png: "image/png", jpg: "image/jpeg", jpeg: "image/jpeg", webp: "image/webp",
};

function attachmentType(file: File) {
  return attachmentTypes[file.name.split(".").pop()?.toLowerCase() ?? ""];
}

function readAttachment(file: File): Promise<{ name: string; data_url: string }> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve({ name: file.name, data_url: String(reader.result) });
    reader.onerror = () => reject(new Error(`无法读取附件 ${file.name}`));
    reader.readAsDataURL(file.slice(0, file.size, attachmentType(file)));
  });
}

// The layer projection from affectUI's Layer Stack, with the workbench grid on each face.
function WorkspaceLayers() {
  return <div className="doc-cover-art" aria-hidden="true">
    <svg viewBox="0 0 292 138" focusable="false">
      <path className="doc-art-guides" d="m15 117 172-86m-82 103 160-80M68 55l163 81M9 62l146 73" />
      {[59, 36, 12].map(y => <g key={y} transform={`translate(154 ${y})`}>
        <g transform="translate(0 6) matrix(1 .5 -1 .5 0 0)"><rect className="doc-art-side" width="66" height="66" rx="4"/></g>
        <g transform="matrix(1 .5 -1 .5 0 0)">
          <rect className="doc-art-face" width="66" height="66" rx="4"/>
          <path className="doc-art-grid" d="M22 0v66M44 0v66M0 22h66M0 44h66"/>
        </g>
      </g>)}
    </svg>
  </div>;
}

export default function DocumentFiles({ home = false, onName }: { home?: boolean; onName?: (name: string) => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const nameInput = useRef<HTMLInputElement>(null);
  const upload = useRef<HTMLInputElement>(null);
  const [library, setLibrary] = useState<DocumentLibrary | null>(null);
  const [listError, setListError] = useState("");
  const [dialogOpen, setDialogOpen] = useState(false);
  const files = library?.documents ?? [];
  const currentId = home ? null : documentId;
  const [name, setName] = useState("");
  const [statement, setStatement] = useState("");
  const [constraints, setConstraints] = useState("");
  const [guidance, setGuidance] = useState("");
  const [attachments, setAttachments] = useState<File[]>([]);
  const attachmentInput = useRef<HTMLInputElement>(null);
  const [query, setQuery] = useState("");
  const search = query.trim().toLocaleLowerCase();
  const visibleFiles = search ? files.filter(file => file.name.toLocaleLowerCase().includes(search)) : files;
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const operation = useRef(false);
  const latestList = useRef(0);
  const refresh = useCallback(async () => {
    const request = ++latestList.current;
    try {
      const result = await listDocuments();
      if (request !== latestList.current) return;
      if (!result) throw new Error("当前服务未提供工程列表。");
      setListError("");
      setLibrary(result);
      const file = result.documents.find(f => f.id === currentId);
      if (file) {
        document.title = `${file.name} · AnGrid`;
        onName?.(file.name);
      }
    } catch (reason) {
      if (request === latestList.current) setListError(reason instanceof Error ? reason.message : String(reason));
    }
  }, [onName, currentId]);
  useEffect(() => {
    if (home) document.title = "工程列表 · AnGrid";
    else void refresh(); // Load the editor's document name even with the dialog closed.
    return () => { ++latestList.current; };
  }, [refresh, home]);
  useEffect(() => {
    if (!home && !dialogOpen) return;
    const stop = syncWhileOpen(refresh, 2000);
    return () => { stop(); ++latestList.current; };
  }, [refresh, home, dialogOpen]);
  useEffect(() => {
    if (!listError || library) return;
    const timer = window.setInterval(refresh, 2500);
    return () => window.clearInterval(timer);
  }, [refresh, listError, library]);

  async function openNew(create: () => Promise<WorkspaceDocument>, progress: string) {
    if (operation.current) return;
    operation.current = true;
    setBusy(progress);
    setError("");
    try {
      const file = await create();
      window.location.assign(openDocumentUrl(file.id));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
      setBusy("");
      operation.current = false;
    }
  }

  function addAttachments(files: File[]) {
    const next = [...attachments, ...files];
    const unsupported = files.find(file => !attachmentType(file));
    if (unsupported) {
      setError(`附件 ${unsupported.name} 的格式未受支持。`);
      return;
    }
    if (new Set(next.map(file => file.name.toLowerCase())).size !== next.length) {
      setError("已有同名附件，请先移除旧文件。");
      return;
    }
    if (next.reduce((total, file) => total + file.size, 0) > 32 * 1024 * 1024) {
      setError("附件合计超过 32 MiB，请减少附件后重试。");
      return;
    }
    setAttachments(next);
    setError("");
  }

  const controls = <div className="doc-actions">
        <form className="doc-form" onSubmit={event => {
          event.preventDefault();
          if (!name.trim() || !statement.trim()) return;
          void openNew(async () => createDocument(name.trim(), {
            task_statement: statement,
            task_constraints: constraints,
            ...(guidance.trim() ? { solution_guidance: guidance.trim() } : {}),
            task_attachments: await Promise.all(attachments.map(readAttachment)),
          }), "正在新建工程…");
        }}>
          <label htmlFor="new-document-name">新工程名称</label>
          <input id="new-document-name" ref={nameInput} value={name} autoComplete="off" placeholder="输入工程名称"
            onChange={event => setName(event.target.value)} disabled={!!busy}/>
          <div className="doc-task-fields">
            <label htmlFor="new-task-statement">原始题面</label>
            <textarea id="new-task-statement" rows={4} required maxLength={20000} value={statement} disabled={!!busy}
              placeholder="粘贴题目原文" onChange={event => setStatement(event.target.value)}/>
            <label htmlFor="new-task-constraints">补充限制（可选）</label>
            <textarea id="new-task-constraints" rows={2} maxLength={20000} value={constraints} disabled={!!busy}
              onChange={event => setConstraints(event.target.value)}/>
            <label htmlFor="new-solution-guidance">参考解法（可选，仅供拆题和求解）</label>
            <textarea id="new-solution-guidance" rows={2} maxLength={20000} value={guidance} disabled={!!busy}
              onChange={event => setGuidance(event.target.value)}/>
            <button type="button" className="doc-button" disabled={!!busy} onClick={() => attachmentInput.current?.click()}>
              <Paperclip size={15}/>添加模型或截图</button>
            <small>GLB 模型会先载入工程，再按当前场景拆题。可附 PNG、JPEG 或 WebP 参考图，合计最多 32 MiB。</small>
            <input ref={attachmentInput} type="file" multiple hidden accept=".glb,.png,.jpg,.jpeg,.webp"
              aria-label="任务附件" onChange={event => {
                addAttachments(Array.from(event.target.files ?? [])); event.target.value = "";
              }}/>
            {attachments.length > 0 && <ul className="doc-task-attachments">{attachments.map(file =>
              <li key={file.name}><span>{file.name}</span>
                <button type="button" aria-label={`移除 ${file.name}`} disabled={!!busy}
                  onClick={() => { setAttachments(items => items.filter(item => item !== file)); setError(""); }}><X size={15}/></button>
              </li>)}</ul>}
          </div>
          <button className="doc-button doc-button-primary" disabled={!!busy || !name.trim() || !statement.trim()}>
            <Plus size={16}/>新建工程并拆题</button>
        </form>
        <div className="doc-local-file">
          <button className="doc-button" disabled={!!busy} onClick={() => upload.current?.click()}><Upload size={15}/>打开本地工程文件</button>
          <p>将本地 .angrid 文件作为副本导入工作区。</p>
          <input aria-label="打开本地 .angrid 工程文件" type="file" ref={upload} accept=".angrid" hidden
            onChange={event => {
              const file = event.target.files?.[0];
              event.target.value = "";
              if (file) void openNew(() => importDocument(file), "正在打开文件…");
            }}/>
          {currentId && files.some(file => file.id === currentId) &&
            <a className="doc-download" href={downloadDocumentUrl(documentId)} download><Download size={15}/>下载当前工程文件</a>}
        </div>
        {busy && <p className="doc-notice" role="status">{busy}</p>}
        {error && <p className="doc-notice doc-error" role="alert">{error}</p>}
  </div>;

  // Adapted from affectUI's Files screen: search and folder rows share the live document list.
  const fileList = <section className="doc-list-section" aria-label="浏览工程">
        <div className="doc-list-heading"><div><h2>已保存的工程</h2>
          {library && <span className="doc-count" aria-label={`${files.length} 个工程`}>{files.length.toLocaleString()}</span>}
        </div>
        <label className="doc-search"><Search size={16} aria-hidden="true"/>
          <input type="search" aria-label="搜索工程" placeholder="搜索工程名称" value={query} onChange={event => setQuery(event.target.value)}/>
        </label></div>
        {listError && <div className="library-error doc-notice doc-error"><p role="alert">无法读取工程列表 · {listError}</p>
          <button type="button" onClick={() => void refresh()}>重试</button></div>}
        {!listError && !library && <p className="doc-empty" role="status">正在读取工程列表…</p>}
        {library && !visibleFiles.length && <div className="doc-empty" role="status"><FolderOpen size={22} aria-hidden="true"/>
          {files.length ? <><p>没有找到匹配的工程。</p><button type="button" onClick={() => setQuery("")}>清除搜索</button></>
            : <p>还没有工程，可以新建或导入一个。</p>}</div>}
        <ul className="doc-rows" aria-label="已保存的工程">{visibleFiles.map(file => <li key={file.id} data-document-id={file.id}>
          <a className="doc-row-main" href={openDocumentUrl(file.id)} aria-label={`打开 ${file.name}`}
            aria-current={file.id === currentId ? "page" : undefined}>
            <span className="doc-file-icon" aria-hidden="true">{file.id === "default" ? <Boxes size={21}/> : <FileBox size={19}/>}</span>
            <span className="doc-row-text"><strong title={file.name}>{file.name}</strong><small>{file.id === "default" ? "工作区默认工程" : ".angrid"}</small></span>
            {file.id === currentId && <span className="doc-current">当前文件</span>}
          </a>
          <a className="doc-external" href={openDocumentUrl(file.id)} target="_blank" rel="noopener noreferrer"
            title="在新标签页打开" aria-label={`在新标签页打开 ${file.name}`}><ExternalLink size={15}/></a>
        </li>)}</ul>
  </section>;

  if (home) return <div className="document-library" data-theme="dark">
    <header className="topbar"><div className="brand"><span className="brand-mark"><Boxes size={24}/></span>
      <strong>AnGrid</strong></div><span className="top-divider"/><span className="workspace-name">几何工作台</span></header>
    <main className="doc-workspace">
      <header className="doc-cover"><div className="doc-cover-copy"><h1><GradientText
        colors={["var(--ink)", "var(--green)", "#c7d6ff", "#91d1ef"]} speed={16}>工程列表</GradientText></h1>
        <p>打开工程，继续编辑三维场景或回放操作历史。</p>
        <button type="button" className="doc-cover-jump" onClick={() => nameInput.current?.focus()}>新建或导入<ArrowDown size={13} aria-hidden="true"/></button>
      </div><WorkspaceLayers/></header>
      <div className="doc-layout">
        <div className="doc-library-files">{fileList}
          {library && <details className="doc-storage" open><summary><HardDrive size={16} aria-hidden="true"/>本机存储</summary>
            <dl className="library-storage doc-paths">
              <div><dt><FolderOpen size={14} aria-hidden="true"/>工程文件目录</dt><dd>{library.project_directory ?? (library.project_directory === null ? "临时工作区" : "服务未提供目录")}</dd></div>
              <div><dt><Database size={14} aria-hidden="true"/>默认工程数据库</dt><dd>{library.default_document_path ?? (library.default_document_path === null ? "临时工作区" : "独立 SQLite 文件")}</dd></div>
            </dl></details>}
        </div>
        <aside className="doc-side"><section className="doc-panel" aria-label="添加工程"><h2><Box size={18} aria-hidden="true"/>新建或导入</h2>{controls}</section></aside>
      </div>
    </main>
  </div>;
  return <>
    <button className="doc-button doc-trigger" aria-haspopup="dialog" onClick={() => {
      setError(""); setQuery(""); dialog.current?.showModal(); setDialogOpen(true);
    }}><FolderOpen size={15}/>工程文件</button>
    <dialog ref={dialog} className="doc-dialog" aria-label="工程文件" onClose={() => setDialogOpen(false)}>
      <header className="doc-dialog-heading"><h2><FolderOpen size={19} aria-hidden="true"/>工程文件</h2><button aria-label="关闭工程窗口" onClick={() => dialog.current?.close()}>
        <X size={18}/></button></header>
      <div className="doc-dialog-body">{fileList}{controls}</div>
    </dialog>
  </>;
}
