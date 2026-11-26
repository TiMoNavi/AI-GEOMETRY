import { useCallback, useEffect, useRef, useState } from "react";
import { Download, ExternalLink, File, FolderOpen, Plus, Upload, X } from "lucide-react";
import { createDocument, documentId, downloadDocumentUrl, importDocument, listDocuments, openDocumentUrl,
  type WorkspaceDocument } from "./documents";

export default function DocumentFiles({ onName }: { onName?: (name: string) => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const upload = useRef<HTMLInputElement>(null);
  const [files, setFiles] = useState<WorkspaceDocument[]>([]);
  const [supported, setSupported] = useState(true);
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
      setSupported(result !== null);
      setFiles(result ?? []);
      const file = result?.find(f => f.id === documentId);
      if (file) {
        document.title = `${file.name} · AnGrid`;
        onName?.(file.name);
      }
    } catch (reason) {
      if (request === latestList.current) setError(reason instanceof Error ? reason.message : String(reason));
    }
  }, [onName]);
  useEffect(() => {
    void refresh();
    function onFocus() { if (dialog.current?.open) void refresh(); }
    window.addEventListener("focus", onFocus);
    return () => { ++latestList.current; window.removeEventListener("focus", onFocus); };
  }, [refresh]);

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

  if (!supported) return null;
  return <>
    <button className="files-trigger" aria-haspopup="dialog" onClick={() => {
      setError(""); void refresh(); dialog.current?.showModal();
    }}><FolderOpen size={15}/>工程文件</button>
    <dialog ref={dialog} className="files-dialog" aria-label="工程文件">
      <header><h2>工程文件</h2><button aria-label="关闭工程窗口" onClick={() => dialog.current?.close()}>
        <X size={18}/></button></header>
      <div className="files-body">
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
          {files.some(file => file.id === documentId) &&
            <a href={downloadDocumentUrl(documentId)} download><Download size={15}/>下载当前工程文件</a>}
        </div>
        {busy && <p role="status">{busy}</p>}
        {error && <p className="session-error" role="alert">{error}</p>}
        <h3>最近打开的工程</h3>
        <ul>{files.map(file => <li key={file.id} data-document-id={file.id}>
          <a href={openDocumentUrl(file.id)} aria-label={`打开 ${file.name}`}
            aria-current={file.id === documentId ? "page" : undefined}>
            <File size={15}/><span>{file.name}</span>{file.id === documentId && <small>当前文件</small>}
          </a>
          <a href={openDocumentUrl(file.id)} target="_blank" rel="noopener noreferrer"
            title="在新标签页打开" aria-label={`在新标签页打开 ${file.name}`}><ExternalLink size={15}/></a>
        </li>)}</ul>
      </div>
    </dialog>
  </>;
}
