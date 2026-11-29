import { useCallback, useEffect, useLayoutEffect, useMemo, useState } from "react";
import { ViewportControlsHost } from "./ViewportControlsHost";
import { disposeSection, isStoredLeaf, leafDetail, materialSection } from "./materialSection";
import { loadParts, type DisplaySnapshot } from "./displaySurface";
import type { Cube } from "../../model/replay";
import type { MaterialView, VisualizationReceipt } from "../../model/visualization";
import type { VoxelPart } from "../../geometry/surfaceVoxels";
import Scene from "./Scene";

const empty: Cube[] = [];
const ignore = () => {};
const widths = (values: Iterable<number>) => [...new Set(values)].sort((a,b) => b-a)
  .map(n => Number(n.toPrecision(5)).toLocaleString("en-US", {minimumFractionDigits:2, maximumFractionDigits:10})).join(" / ");

export default function MaterialViewport({view, receipt, cubes, cellSize, onReady}: {
  view: MaterialView; receipt: VisualizationReceipt; cubes: Cube[]; cellSize: number;
  onReady: (receipt: VisualizationReceipt, issue?: string) => void;
}) {
  const {branch, step} = receipt.snapshot!;
  const {entity, part} = view;
  const cells = useMemo(() => cubes.filter(c => c.entityId === entity && c.partId === part).filter(isStoredLeaf),
    [cubes, entity, part]);
  const snapshot = useMemo(() => ({branch,step,cubes:cells}), [branch,step,cells]);
  const [loaded,setLoaded] = useState<{snapshot: DisplaySnapshot; source?: VoxelPart; error?: string}>();
  useEffect(() => {
    let active = true;
    if (cells.some(c => c.sourceReadable)) {
      loadParts(snapshot,{entity,part}).then(parts => {
        if (active) setLoaded({snapshot,source:parts[0]});
      }, e => { if (active) setLoaded({snapshot,error:String(e)}); });
    } else setLoaded({snapshot,error:"该快照没有可读取的部件源曲面"});
    return () => {active=false;};
  }, [snapshot, cells, entity, part]);
  const current = loaded?.snapshot === snapshot ? loaded : undefined;
  const model = useMemo(() => cells.length && (view.kind !== "cut" || current?.source)
    ? materialSection(cells,current?.source,view) : null, [cells,current?.source,view]);
  useEffect(() => () => { if (model) disposeSection(model.root); }, [model]);
  const [choice, setChoice] = useState<{view: MaterialView; id: string}>();
  const id = choice?.view === view ? choice.id : model?.recordedLeaf?.id;
  const picked = id ? model?.boundary.find(c => c.id === id) : undefined;
  const patches = picked && model?.patches.get(picked.id);
  useLayoutEffect(() => { model?.select(picked); }, [model,picked]);
  const detail = useMemo(() => picked && patches && leafDetail(picked,patches), [picked,patches]);
  useEffect(() => () => { if (detail) disposeSection(detail); }, [detail]);
  const pick = (id: string) => setChoice({view,id});
  const issue = !cells.length ? "在该历史快照中找不到部件叶格" : current?.error;
  const ready = useCallback((_: VisualizationReceipt, error?: string) => {
    if (current || error) onReady(receipt, issue || error);
  }, [current,receipt,issue,onReady]);
  useEffect(() => { if (issue) onReady(receipt,issue); }, [issue,receipt,onReady]);
  const cut = view.kind === "cut";
  const boundaryWidths = widths(model?.boundary.map(c => c.size) ?? []);
  const availablePatches = model && [...model.patches.values()].some(list => list.length);
  return <div className="view material-viewport" data-material-view={view.kind} data-material-entity={entity}>
    {model && <Scene surface={model.root} surfaceAngle={picked?.id} cubes={empty} inspected={null} onInspect={ignore} cellSize={cellSize}
      visualization={receipt} onReviewReady={ready} onPickLeaf={cut ? undefined : pick}/>}
    <div className="material-caption" aria-label="材料剖视">
      <strong>{entity}{part !== entity && " / " + part} · {cut ? "平面切割" : view.kind === "section" ? "测量截面" :
        view.kind === "leaf" ? "读格位置剖视" : "部件中央剖视"}</strong>
      {model && !!model.solidWidths.size && <span><i className="solid-key"/>实心格 {widths(model.solidWidths)} m</span>}
      {boundaryWidths && <span><i className="boundary-key"/>边界格 {boundaryWidths} m</span>}
      {availablePatches && <span><i className="face-key"/>格内原面片</span>}
      {current?.source?.capFaces?.length && cut ? <span><i className="face-key"/>封盖 {current.source.capFaces.length} 个三角面</span> : null}
      {view.kind === "section" && <small>{view.space === "world" ? "世界" : "部件"}切平面过
        （{view.point.map(n => Number(n.toPrecision(6))).join(", ")}）m</small>}
      {receipt.result_summary && <small>{receipt.result_summary}</small>}
      {!current && <small role="status">正在读取历史曲面…</small>}
      {issue && <small role="status">{issue}</small>}
      {current?.source && boundaryWidths && !availablePatches && <small>此剖面未取得格内原面片</small>}
    </div>
    {model && model.boundary.length > 0 && <aside className="material-inspector" aria-label="边界格面片">
      <label>边界格<select aria-label="查看剖面边界格" value={picked?.id ?? ""} onChange={e => pick(e.target.value)}>
        <option value="">点选虚线格</option>
        {model.boundary.map(c => <option key={c.id} value={c.id}>D{c.cellAddress.depth} · Morton {c.cellAddress.morton}</option>)}
      </select></label>
      {detail && picked && <><div className="material-detail"><ViewportControlsHost.Provider value={null}>
        <Scene surface={detail} cubes={empty} inspected={null} onInspect={ignore} cellSize={picked.size}/>
      </ViewportControlsHost.Provider></div>
        <small>{widths([picked.size])} m · {view.kind === "leaf" && picked === model.recordedLeaf && view.patches ? "回执本页 " : ""}
          {patches?.length} 片{patches?.length ? " · 源面 #" +
          patches.slice(0,3).map(p => p.face_id).join("、#") + (patches.length > 3 ? "…" : "") : ""}</small></>}
    </aside>}
  </div>;
}
