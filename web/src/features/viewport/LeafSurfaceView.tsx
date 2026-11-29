import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { disposeSection, leafDetail } from "./materialSection";
import type { SurfacePatch } from "../../model/visualization";
import Scene from "./Scene";
import { ViewportControlsHost } from "./ViewportControlsHost";
import { callTool } from "../../api/session";
import type { Cube, Vec3 } from "../../model/replay";

interface Leaf {
  entityId: string; partId: string; branch: string; step: number;
  depth: number; morton: number; faceId?: number; sessionId?: string;
}
interface Page {
  address: { lower_m: Vec3; upper_m: Vec3 };
  evidence: { patch_coverage: string }; candidate_count: number;
  patches: SurfacePatch[]; next_offset: number | null;
}
const noCubes: Cube[] = [];
const ignorePick = () => {};

function drawLeaf(bounds: Page["address"], patches: SurfacePatch[]) {
  const width = bounds.upper_m[0] - bounds.lower_m[0];
  const group = leafDetail({localCorner: bounds.lower_m, size: width}, patches);
  return {group, width, release: () => disposeSection(group)};
}

function LeafDialog({ leaf, close }: { leaf: Leaf; close: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [model, setModel] = useState<ReturnType<typeof drawLeaf>>();
  const [status, setStatus] = useState("读取裁剪曲面…");
  const [error, setError] = useState("");
  useEffect(() => { dialog.current?.showModal(); }, []);
  const { branch, step, entityId, partId, depth, morton, faceId, sessionId } = leaf;
  useEffect(() => {
    let active = true;
    let rendered: ReturnType<typeof drawLeaf> | undefined;
    async function load() {
      const patches: SurfacePatch[] = [];
      let offset = 0;
      const traceId = crypto.randomUUID();
      for (;;) {
        const { result } = await callTool<Page>("geometry-read-cell-surface", { branch, step,
          entity_id: entityId, part_id: partId, depth, morton, offset, limit: 256 },
          { branch, session_id: sessionId, traceId, source_message: "显示选中叶格内的裁剪曲面" }, 120000);
        if (!active) return;
        patches.push(...result.patches.filter(p => faceId === undefined || p.face_id === faceId));
        if (result.next_offset === null) {
          rendered = drawLeaf(result.address, patches);
          setModel(rendered);
          setStatus(`${Number(rendered.width.toPrecision(7))} m · ${patches.length} 片 · ${result.evidence.patch_coverage === "complete_for_source_mesh" ? "源面覆盖完整" : "仅已记录的候选面"}`);
          return;
        }
        if (result.next_offset <= offset) throw new Error("曲面分页未前进。");
        offset = result.next_offset;
        setStatus(`已检查 ${offset} / ${result.candidate_count} 个候选面`);
      }
    }
    load().catch(reason => { if (active) setError(String(reason)); });
    return () => { active = false; rendered?.release(); };
  }, [branch, step, entityId, partId, depth, morton, faceId, sessionId]);
  return createPortal(<dialog ref={dialog} aria-label="格内曲面" className="leaf-view-dialog" onClose={close}>
    <header><div><strong>格内曲面</strong><small>{branch} · 第 {step} 步 · {entityId} / {partId} · 第 {depth} 层 · Morton {morton}
      {faceId !== undefined && ` · 源面 #${faceId}`}</small></div>
      <button type="button" onClick={() => dialog.current?.close()}>关闭</button></header>
    <div className="leaf-view-scene"><ViewportControlsHost.Provider value={null}>
      {model && <Scene cubes={noCubes} inspected={null} onInspect={ignorePick} cellSize={model.width} surface={model.group}/>}
    </ViewportControlsHost.Provider></div>
    <output role={error ? "alert" : "status"}>{error || status}</output>
  </dialog>, document.body);
}

export function LeafSurfaceButton(leaf: Leaf) {
  const [open, setOpen] = useState(false);
  return <><button className="leaf-view-trigger" type="button" onClick={() => setOpen(true)}>查看格内曲面</button>
    {open && <LeafDialog key={JSON.stringify(leaf)} leaf={leaf} close={() => setOpen(false)}/>}</>;
}
