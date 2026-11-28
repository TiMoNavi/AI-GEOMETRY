import { useEffect, useRef, useState } from "react";
import { Images, X } from "lucide-react";
import { captureViews, type CapturedViews } from "../../api/session";

interface Target {
  sessionId: string;
  branch: string;
  step: number;
}

const viewNames: Record<string, string> = {
  front: "正视图", back: "后视图", right: "右视图", left: "左视图",
  top: "俯视图", bottom: "仰视图", isometric: "等距视图",
};

function Gallery({ target, onClose }: { target: Target; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [capture, setCapture] = useState<CapturedViews | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    const element = dialog.current!;
    element.showModal();
    let open = true;
    captureViews(target.sessionId, target.branch, target.step).then(result => {
      if (open) setCapture(result);
    }).catch(reason => {
      if (open) setError(reason instanceof Error ? reason.message : String(reason));
    });
    return () => { open = false; element.close(); };
  }, [target]);
  return <dialog ref={dialog} className="capture-dialog" aria-labelledby="capture-title" onClose={onClose}>
    <header><div><h2 id="capture-title">多视角图像</h2>
      <p>{target.branch} · 第 {target.step} 步的终态{capture && ` · 世界 v${capture.world_version}`}</p>
    </div><button aria-label="关闭多视角图像" onClick={() => dialog.current?.close()}><X size={18}/></button></header>
    {error ? <p role="alert">{error}</p> : capture
      ? <div className="capture-grid">{capture.images.map(image =>
          <figure key={image.view}>
            <img src={`data:${image.mime_type};base64,${image.data}`} width={image.width} height={image.height}
              alt={viewNames[image.view] ?? image.view}/>
            <figcaption>{viewNames[image.view] ?? image.view}</figcaption>
          </figure>)}</div>
      : <p role="status">正在生成视图…</p>}
  </dialog>;
}

export default function ViewCapture(props: Target) {
  const [target, setTarget] = useState<Target | null>(null);
  return <><button className="capture-action" onClick={() => setTarget({ ...props })}>
    <Images size={15}/>多视图</button>
    {target && <Gallery target={target} onClose={() => setTarget(null)}/>}
  </>;
}
