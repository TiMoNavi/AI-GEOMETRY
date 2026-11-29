import { useEffect, useRef, useState } from "react";
import { Images, X } from "lucide-react";
import { captureViews, type CapturedViews } from "../../api/session";
import type { FrameEntity } from "../../model/replay";

interface Target {
  sessionId: string;
  branch: string;
  step: number;
  entities: FrameEntity[];
}

const viewNames: Record<string, string> = {
  front: "正视图", back: "后视图", right: "右视图", left: "左视图",
  top: "俯视图", bottom: "仰视图", isometric: "等距视图", sheet: "六视图拼图",
};

function Gallery({ target, onClose }: { target: Target; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [entityId, setEntityId] = useState("");
  const [partId, setPartId] = useState("");
  const [sheet, setSheet] = useState(false);
  const [loaded, setLoaded] = useState<{key: string; capture?: CapturedViews; error?: string}>();
  const key = JSON.stringify([entityId, partId, sheet]);
  const capture = loaded?.key === key ? loaded.capture : undefined;
  const error = loaded?.key === key ? loaded.error : undefined;
  const parts = target.entities.find(entity => entity.id === entityId)?.part_ids ?? [];
  useEffect(() => {
    const element = dialog.current!;
    element.showModal();
    return () => element.close();
  }, []);
  useEffect(() => {
    let open = true;
    captureViews(target.sessionId, target.branch, target.step, {
      ...(entityId && {entity_id: entityId}), ...(partId && {part_id: partId}), ...(sheet && {layout: "sheet"}),
    }).then(result => { if (open) setLoaded({key, capture: result}); })
      .catch(reason => { if (open) setLoaded({key, error: String(reason)}); });
    return () => { open = false; };
  }, [target, key, entityId, partId, sheet]);
  return <dialog ref={dialog} className="capture-dialog" aria-labelledby="capture-title" onClose={onClose}>
    <header><div><h2 id="capture-title">多视角图像</h2>
      <p>{target.branch} · 第 {target.step} 步的终态{capture && ` · 世界 v${capture.world_version}`}</p>
    </div><button aria-label="关闭多视角图像" onClick={() => dialog.current?.close()}><X size={18}/></button></header>
    <div className="capture-options">
      <label>取景对象<select value={entityId} onChange={event => { setEntityId(event.target.value); setPartId(""); }}>
        <option value="">整个场景</option>
        {target.entities.map(entity => <option key={entity.id} value={entity.id}>{entity.id}</option>)}
      </select></label>
      {parts.length > 0 && <label>取景部件<select value={partId} onChange={event => setPartId(event.target.value)}>
        <option value="">整个对象</option>{parts.map(id => <option key={id}>{id}</option>)}
      </select></label>}
      <label>图像布局<select value={sheet ? "sheet" : "separate"} onChange={event => setSheet(event.target.value === "sheet")}>
        <option value="separate">分图</option><option value="sheet">六视图拼图</option>
      </select></label>
    </div>
    {error ? <p role="alert">{error}</p> : capture
      ? <div className={sheet ? "capture-grid capture-sheet" : "capture-grid"}>{capture.images.map(image =>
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
