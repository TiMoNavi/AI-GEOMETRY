import { useCallback, useEffect, useRef, useState } from "react";
import { Boxes, Download, ExternalLink, File, FolderOpen, Plus, Upload, X } from "lucide-react";
import { createDocument, documentId, downloadDocumentUrl, importDocument, listDocuments, openDocumentUrl,
  type DocumentLibrary, type WorkspaceDocument } from "../../api/documents";
import { syncWhileOpen } from "../../api/workspaceSync";

export default function DocumentFiles({ home = false, onName }: { home?: boolean; onName?: (name: string) => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const upload = useRef<HTMLInputElement>(null);
  const [library, setLibrary] = useState<DocumentLibrary | null>(null);
  const [listError, setListError] = useState("");
  const [dialogOpen, setDialogOpen] = useState(false);
  const files = library?.documents ?? [];
  const currentId = home ? null : documentId;
  const [name, setName] = useState("");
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

  const controls = <>
        <form onSubmit={event => {
          event.preventDefault();
          if (name.trim()) void openNew(() => createDocument(name.trim()), "正在新建文件…");
        }}>
          <label htmlFor="new-document-name">新工程名称</label>
          <div><input id="new-document-name" value={name} autoComplete="off" placeholder="输入文件名"
            onChange={event => setName(event.target.value)} disabled={!!busy}/>
            <button disabled={!!busy || !name.trim()}><Plus size={14}/>新建空白工程</button></div>
        </form>
        <div className="files-actions">
          <button disabled={!!busy} onClick={() => upload.current?.click()}><Upload size={15}/>打开本地工程文件</button>
          <input aria-label="打开本地 .angrid 工程文件" type="file" ref={upload} accept=".angrid" hidden
            onChange={event => {
              const file = event.target.files?.[0];
              event.target.value = "";
              if (file) void openNew(() => importDocument(file), "正在打开文件…");
            }}/>
          {currentId && files.some(file => file.id === currentId) &&
            <a href={downloadDocumentUrl(documentId)} download><Download size={15}/>下载当前工程文件</a>}
        </div>
        {busy && <p role="status">{busy}</p>}
        {error && <p className="session-error" role="alert">{error}</p>}
  </>;
  const fileList = <>
        {listError && <div className="library-error"><p role="alert">无法读取工程列表 · {listError}</p>
          <button type="button" onClick={() => void refresh()}>重试</button></div>}
        {!listError && !library && <p role="status">正在读取工程列表…</p>}
        {library && !files.length && <p>暂无工程。</p>}
        <ul aria-label="已保存的工程">{files.map(file => <li key={file.id} data-document-id={file.id}>
          <a href={openDocumentUrl(file.id)} aria-label={`打开 ${file.name}`}
            aria-current={file.id === currentId ? "page" : undefined}>
            <File size={17}/><span>{file.name}</span>{file.id === currentId && <small>当前文件</small>}
          </a>
          <a href={openDocumentUrl(file.id)} target="_blank" rel="noopener noreferrer"
            title="在新标签页打开" aria-label={`在新标签页打开 ${file.name}`}><ExternalLink size={15}/></a>
        </li>)}</ul>
  </>;

  if (home) return <>
    <header className="topbar"><div className="brand"><span className="brand-mark"><Boxes size={24}/></span>
      <strong>AnGrid</strong></div><span className="top-divider"/><span className="workspace-name">几何工作台</span></header>
    <main className="library-home"><h1>工程列表</h1>
      <div className="library-layout">
        <section className="library-files files-body" aria-label="浏览工程">{fileList}</section>
        <section className="library-controls files-body" aria-label="添加工程">{controls}</section>
      </div>
      {library && <dl className="library-storage">
        <div><dt>工程文件目录</dt><dd>{library.project_directory ?? (library.project_directory === null ? "临时工作区" : "服务未提供目录")}</dd></div>
        <div><dt>默认工程数据库</dt><dd>{library.default_document_path ?? (library.default_document_path === null ? "临时工作区" : "独立 SQLite 文件")}</dd></div>
      </dl>}
    </main>
  </>;
  return <>
    <button className="files-trigger" aria-haspopup="dialog" onClick={() => {
      setError(""); dialog.current?.showModal(); setDialogOpen(true);
    }}><FolderOpen size={15}/>工程文件</button>
    <dialog ref={dialog} className="files-dialog" aria-label="工程文件" onClose={() => setDialogOpen(false)}>
      <header><h2>工程文件</h2><button aria-label="关闭工程窗口" onClick={() => dialog.current?.close()}>
        <X size={18}/></button></header>
      <div className="files-body">{controls}
        <h3>已保存的工程</h3>{fileList}
      </div>
    </dialog>
  </>;
}
