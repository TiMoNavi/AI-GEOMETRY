import { useEffect, useMemo, useState } from "react";
import * as THREE from "three";
import { documentId } from "../../api/documents";
import type { Cube } from "../../model/replay";
import type { AssetGeometry, VisualizationReceipt } from "../../model/visualization";
import type { RecordedCall } from "../history/RecentCallHistory";
import Scene from "./Scene";

const emptyScene: Cube[] = [];
const ignorePick = () => {};

function recordedContext(asset: AssetGeometry, calls: RecordedCall[], callId?: number) {
  const bounds = new Map<string, AssetGeometry["bounds"][number]>();
  const samples = new Map<string, AssetGeometry["triangles"]>();
  const boxKey = (box: AssetGeometry["bounds"][number]) => JSON.stringify([box.min, box.max]);
  if (asset.component_id && callId !== undefined) {
    const at = calls.find(call => call.id === callId)?.finished_at;
    for (const call of calls) {
      const previous = call.visualization?.asset_geometry;
      if (call.id >= callId || call.status !== "ok" || !previous || previous.asset_ref !== asset.asset_ref) continue;
      if (at && call.finished_at && call.finished_at > at) continue;
      if (previous.part_id !== asset.part_id && !(call.tool === "import_model" && !previous.part_id)) continue;
      for (const box of previous.bounds) bounds.set(boxKey(box), box);
      // One recorded page per neighbouring component keeps the overview legible across repeated inspections.
      if (previous.component_id && previous.component_id !== asset.component_id && previous.triangles.length) {
        samples.set(previous.component_id, previous.triangles);
      }
    }
    for (const box of asset.bounds) bounds.delete(boxKey(box));
  }
  return {bounds: [...bounds.values()], triangles: [...samples.values()].flat()};
}

function addBounds(group: THREE.Group, bounds: AssetGeometry["bounds"], selected: boolean) {
  for (const {min, max} of bounds) {
    const box = new THREE.Box3(new THREE.Vector3(...min), new THREE.Vector3(...max));
    if (!box.getSize(new THREE.Vector3()).lengthSq()) continue;
    const helper = new THREE.Box3Helper(box, selected ? 0xf2a63d : 0x849cad);
    const material = helper.material as THREE.LineBasicMaterial;
    material.transparent = !selected;
    material.opacity = selected ? 1 : .52;
    material.depthWrite = false;
    material.depthTest = !selected;
    helper.renderOrder = selected ? 3 : 0;
    group.add(helper);
  }
}

function addFaces(group: THREE.Group, triangles: AssetGeometry["triangles"], selected: boolean) {
  if (triangles.length) {
    const geometry = new THREE.BufferGeometry().setAttribute("position",
      new THREE.Float32BufferAttribute(triangles.flat(2), 3));
    const material = new THREE.MeshBasicMaterial({color: selected ? 0x41aa8d : 0x849cad, side: THREE.DoubleSide,
      transparent: !selected, opacity: selected ? 1 : .17, depthWrite: selected,
      polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1});
    group.add(new THREE.Mesh(geometry, material));
    if (selected) group.add(new THREE.LineSegments(new THREE.WireframeGeometry(geometry),
      new THREE.LineBasicMaterial({color: 0x175947})));
  }
}

export default function AssetObservationViewport({asset, calls, callId, receipt, cellSize, onReviewReady}: {
  asset: AssetGeometry; calls: RecordedCall[]; callId?: number; receipt: VisualizationReceipt; cellSize: number;
  onReviewReady: (receipt: VisualizationReceipt, issue?: string) => void;
}) {
  const [focusedCall, setFocusedCall] = useState<number | null>(null);
  const [sampleOnly, setSampleOnly] = useState<number | null>(null);
  const [verified, setVerified] = useState<{id: number; triangles: AssetGeometry["triangles"]} | null>(null);
  const [unavailable, setUnavailable] = useState<number | null>(null);
  const {asset_ref: assetRef, part_id: partId, component_id: componentId, page} = asset;
  const pageOffset = page?.offset, pageCount = page?.count, pageTotal = page?.total;
  const sampleCount = asset.triangles.length;
  useEffect(() => {
    if (callId === undefined || !componentId || pageCount === undefined || pageCount <= sampleCount) return;
    const id = callId;
    const controller = new AbortController();
    async function readPage() {
      try {
        const url = `/api/documents/${encodeURIComponent(documentId)}/calls/${callId}/asset-page`;
        const response = await fetch(url, {signal: AbortSignal.any([controller.signal, AbortSignal.timeout(30000)])});
        if (!response.ok) throw new Error();
        const {asset_geometry: found} = await response.json();
        if (found?.triangle_source !== "verified_asset_page" || found.asset_ref !== assetRef ||
            found.part_id !== partId || found.component_id !== componentId || found.page?.offset !== pageOffset ||
            found.page?.count !== pageCount || found.page?.total !== pageTotal ||
            found.retained_triangle_count !== sampleCount || !Array.isArray(found.triangles) ||
            found.triangles.length !== pageCount) throw new Error();
        if (!controller.signal.aborted) setVerified({id, triangles: found.triangles});
      } catch {
        if (!controller.signal.aborted) setUnavailable(id);
      }
    }
    void readPage();
    return () => controller.abort();
  }, [callId, assetRef, partId, componentId, pageOffset, pageCount, pageTotal, sampleCount]);
  const verifiedPage = verified && verified.id === callId ? verified.triangles : null;
  const showVerified = verifiedPage !== null && sampleOnly !== callId;
  const faces = showVerified ? verifiedPage : asset.triangles;
  const context = useMemo(() => recordedContext(asset, calls, callId), [asset, calls, callId]);
  const focus = focusedCall !== null && focusedCall === callId;
  const boxCount = focus ? 0 : asset.bounds.length + context.bounds.length;
  const group = useMemo(() => {
    const group = new THREE.Group();
    group.userData.framingKey = JSON.stringify([asset.asset_ref, asset.part_id, focus, focus ? callId :
      (context.bounds.length ? "context" : asset.component_id), context.bounds.length]);
    if (!focus) {
      addBounds(group, context.bounds, false);
      addFaces(group, context.triangles, false);
      addBounds(group, asset.bounds, !!asset.component_id);
    }
    addFaces(group, faces, true);
    group.updateMatrixWorld(true);
    return group;
  }, [asset, callId, context, faces, focus]);
  useEffect(() => () => {
    for (const child of group.children) {
      if (child instanceof THREE.Mesh || child instanceof THREE.LineSegments) {
        child.geometry.dispose();
        child.material.dispose();
      }
    }
  }, [group]);
  return <div className="view" data-asset-part={asset.part_id} data-asset-faces={faces.length}
    data-asset-face-source={showVerified ? "verified_asset_page" : "receipt"}
    data-asset-boxes={boxCount} data-context-boxes={focus ? 0 : context.bounds.length}
    data-context-faces={focus ? 0 : context.triangles.length} data-page-offset={asset.page?.offset}>
    <Scene cubes={emptyScene} cellSize={cellSize} inspected={null} onInspect={ignorePick}
      surface={group.children.length ? group : undefined} visualization={receipt} onReviewReady={onReviewReady}/>
    <div className="trace-subject calculation-subject" aria-label="资产局部几何">
      <strong>{asset.component_id ?? asset.part_id} {asset.part_id ? "· " : ""}资产局部坐标</strong>
      {receipt.result_summary && <span>{receipt.result_summary}</span>}
      {receipt.evidence_summary && <small>{receipt.evidence_summary}</small>}
      {!!faces.length && <span><i className="plane-swatch"/>
        {showVerified ? `按原资产核对的本页全部 ${faces.length} 个面` : `本页留存的 ${sampleCount} 个面`}</span>}
      {unavailable === callId && !verifiedPage && <small>未取得经原资产核对的完整页</small>}
      {verifiedPage && callId !== undefined && <button type="button" aria-pressed={!showVerified}
        onClick={() => setSampleOnly(showVerified ? callId : null)}>
        {showVerified ? `只看日志留存的 ${sampleCount} 个面` : `查看核对后的 ${verifiedPage.length} 个面`}</button>}
      {!focus && !!asset.bounds.length && <span><i className={asset.component_id ? "part-swatch" : "cell-swatch"}/>
        {asset.component_id ? "当前组件范围" : "包围框"}</span>}
      {!focus && (context.bounds.length > 0 || context.triangles.length > 0) && <small>
        灰色背景来自此前的资产观察 · {context.bounds.length} 个范围框 · {context.triangles.length} 个面样本
      </small>}
      {callId !== undefined && !!faces.length && (asset.bounds.length > 0 || context.bounds.length > 0) &&
        <button type="button" aria-pressed={focus} onClick={() => setFocusedCall(focus ? null : callId)}>
          {focus ? "返回范围视图" : "聚焦本页面片"}</button>}
    </div>
  </div>;
}
