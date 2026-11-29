import { useContext, useMemo, useState } from "react";
import { ChevronUp, MousePointer2, Scan, X } from "lucide-react";
import Scene from "./Scene";
import { ViewportControlsHost } from "./ViewportControlsHost";
import { LeafSurfaceButton } from "./LeafSurfaceView";
import { RefineLeaf } from "../geometry/RefineLeaf";
import { nextPickRegion, type RegionAddress } from "../../geometry/regionPicking";
import type { Cube, Frame, Ghost, Vec3 } from "../../model/replay";
import { isMatrix } from "../../geometry/pose";
import type { RegionRequest, SharedRegion, ToolAction } from "../../api/session";
import type { VisualizationReceipt } from "../../model/visualization";

interface Props {
  mixedSurface: boolean;
  onMixedSurfaceChange: (value: boolean) => void;
  cubes: Cube[];
  ghosts: Ghost[];
  cellSize: number;
  branch: string;
  step: number;
  version: number;
  canFocus: boolean;
  canEdit: boolean;
  showSnapshot: boolean;
  shared?: SharedRegion | null;
  draft: RegionRequest | null;
  publish: (request: RegionRequest) => Promise<void>;
  selectEntity: (id: string) => void;
  frame: Frame;
  act: (tool: ToolAction, args: Record<string, unknown>, message?: string) => Promise<void>;
  visualization?: VisualizationReceipt | null;
  targetLabel?: string;
  onReviewReady?: (receipt: VisualizationReceipt, issue?: string) => void;
}

function addressOf(region: { entity_id: string; part_id?: string | null;
  depth?: number | null; morton?: number | null }): RegionAddress {
  if (region.part_id == null || region.depth == null || region.morton == null) {
    return { entity_id: region.entity_id };
  }
  return { entity_id: region.entity_id, part_id: region.part_id, depth: region.depth, morton: region.morton };
}

function sameAddress(a: RegionAddress | null, b: RegionAddress) {
  return a?.entity_id === b.entity_id && a?.part_id === b.part_id && a?.depth === b.depth && a?.morton === b.morton;
}

function formatMetres(number: number) {
  return Number(number.toPrecision(6)).toString();
}

export default function RegionViewport({ cubes, ghosts, cellSize, branch, step, version, canFocus, canEdit,
  shared, draft, showSnapshot, publish, selectEntity, frame, act, mixedSurface, onMixedSurfaceChange,
  visualization, targetLabel, onReviewReady }: Props) {
  const controlsHost = useContext(ViewportControlsHost);
  const [requestedDepth, setRequestedDepth] = useState<number | null>(null);
  const displaySnapshot = useMemo(() => frame.cubes.some(cube => cube.sourceReadable)
    ? {branch, step, cubes: frame.cubes} : undefined, [branch, step, frame.cubes]);
  const [inspected, setInspected] = useState<{ id: string; branch: string; step: number } | null>(null);
  const confirmed = showSnapshot && shared?.branch === branch && shared.step === step && shared.world_version === version
    ? shared : null;
  const pending = showSnapshot && draft?.branch === branch && draft.step === step ? draft : null;
  const address = pending ? pending.address : confirmed && addressOf(confirmed);
  const bounds = pending ? pending.preview?.world_bounds_m : confirmed?.world_bounds_m;
  const focusBounds = confirmed?.part_id && confirmed.local_bounds_m;
  const displayFocus = useMemo(() => focusBounds ? {
    key: JSON.stringify([confirmed!.entity_id, confirmed!.part_id]),
    point: focusBounds.min.map((v: number, i: number) => (v + focusBounds.max[i])/2) as Vec3,
  } : undefined, [confirmed?.entity_id, confirmed?.part_id, confirmed?.depth, confirmed?.morton, confirmed?.world_version]);
  const pose = confirmed && cubes.find(cube => cube.entityId === confirmed.entity_id)?.worldPose;
  const outline = pending ? pending.preview?.outline : pose && isMatrix(pose.axes) && confirmed?.local_bounds_m
    ? { ...confirmed.local_bounds_m, pose } : null;
  const picked = inspected && cubes.find(c => c.id === inspected.id);
  const localPreview = picked && inspected.branch === branch && (shared === undefined ||
    (!showSnapshot && inspected.step === step) || (!picked.partId && inspected.step !== step));
  const maxDepth = useMemo(() => cubes.reduce((maximum, cube) => {
    if (address && (address.entity_id !== (cube.entityId ?? cube.id) ||
        (address.part_id && address.part_id !== cube.partId))) return maximum;
    return Math.max(maximum, cube.maxDepth ?? 0);
  }, 0), [cubes, address?.entity_id, address?.part_id]);
  const depth = Math.min(maxDepth, requestedDepth ?? maxDepth);
  const part = confirmed?.parts.find(part => part.part_id === address?.part_id) ??
    (confirmed?.parts.length === 1 ? confirmed.parts[0] : null);
  const depthLabel = maxDepth ? `第 ${depth} 层${part && confirmed?.entity_id === address?.entity_id
    ? ` · ${formatMetres(part.root_size_m / 2 ** depth)} m` : ""}` : "整块";
  function next(cube: Cube) {
    return nextPickRegion(cube, cellSize, address, Math.min(requestedDepth ?? cube.maxDepth ?? 0, cube.maxDepth ?? 0));
  }
  function commit(address: RegionAddress | null, preview?: RegionRequest["preview"]) {
    void publish({ branch, step, address, preview });
  }
  function pick(cube: Cube) {
    if (!canFocus) return;
    const target = next(cube);
    const nextAddress = addressOf(target);
    if (!sameAddress(address, nextAddress)) commit(nextAddress, target);
  }
  function up() {
    if (address?.part_id == null || address.depth == null || address.morton == null) return;
    const parent: RegionAddress = { entity_id: address.entity_id };
    if (address.depth > 0) {
      parent.part_id = address.part_id;
      parent.depth = address.depth - 1;
      parent.morton = Math.floor(address.morton / 8);
    }
    commit(parent);
  }
  const pickedId = address?.entity_id ?? (localPreview && picked ? picked.entityId ?? picked.id : null);
  const corner = bounds?.min ?? (localPreview && picked ? picked.corner : null);
  const localBounds = outline ?? (pending ? bounds : confirmed?.local_bounds_m ?? bounds);
  const width = localBounds && address?.part_id ? formatMetres(localBounds.max[0] - localBounds.min[0]) : null;
  const displayScope = address?.part_id
    ? `部件 ${address.part_id} · 第 ${address.depth} 层 · 边长 ${width ?? "…"} m`
    : address ? "整个物体" : "本地查看";
  const states: Record<string, string> = { solid: "实心叶格", boundary: "边界叶格", unknown: "未知区域", empty: "空区域" };
  const terminal = !pending && confirmed?.node && states[confirmed.node.state];
  const modelId = address?.entity_id ?? (frame.selection.length === 1 ? frame.selection[0] :
    frame.entities?.length === 1 ? frame.entities[0].id : null);
  const model = frame.entities?.find(e => e.id === modelId);
  const targetPart = address?.part_id ?? (model?.part_ids?.length === 1 ? model.part_ids[0] : null);
  const partBounds = targetPart ? model?.part_bounds_m?.[targetPart] : null;
  const coarseWidth = useMemo(() => cubes.reduce((width, c) => c.entityId === modelId &&
    c.partId === targetPart && c.boundary ? Math.max(width, c.size ?? 0) : width, 0),
    [cubes, modelId, targetPart]);

  const regionControls = !visualization && <div className="region-tools">
      <label><MousePointer2 size={14}/>选区粒度
        <input aria-label="选区粒度" type="range" min="0" max={maxDepth} step="1" value={depth} aria-valuetext={depthLabel}
          disabled={!maxDepth} onChange={event => setRequestedDepth(Number(event.target.value))}/>
        <output>{depthLabel}</output>
      </label>
      {canEdit && !pending && confirmed?.node?.state === "boundary" && confirmed.part_id != null && confirmed.depth != null
        ? <RefineLeaf entityId={confirmed.entity_id} partId={confirmed.part_id} depth={confirmed.depth}
            bounds={confirmed.local_bounds_m} width={confirmed.node.size_m} version={version} act={act}/>
        : canEdit && partBounds && coarseWidth > 0 && <button className="view-mode" type="button"
        title={`对 ${modelId} / ${targetPart} 的边界格计算子格，并保存为新的历史步骤`}
        onClick={() => void act("geometry-refine-region", { base_version: version, entity_id: modelId,
          part_id: targetPart, region_m: [partBounds.min, partBounds.max], target_cell_size_m: coarseWidth / 2,
          max_child_tests: 65536, max_triangle_tests: 1000000 }, `细化 ${modelId} / ${targetPart} 的边界格至 ${formatMetres(coarseWidth / 2)} m`)}>
        细化部件至 {formatMetres(coarseWidth / 2)} m</button>}
      <span>{maxDepth ? "点选物体，在框内继续点选局部" : "点选物体"}</span>
    </div>;

  return <>
    {!controlsHost && regionControls}
    <div className="view">
      <Scene cubes={cubes} cellSize={cellSize} ghosts={ghosts} displaySnapshot={displaySnapshot} displayFocus={displayFocus} targetLabel={targetLabel}
        visualization={showSnapshot && (!visualization?.snapshot || (visualization.snapshot.branch === branch &&
          visualization.snapshot.step === step && (visualization.snapshot.world_version == null ||
            visualization.snapshot.world_version === version))) ? visualization : null} onReviewReady={onReviewReady}
        mixedSurface={mixedSurface} onMixedSurfaceChange={onMixedSurfaceChange} regionControls={regionControls}
        inspected={localPreview && picked ? picked.id : null}
        onInspect={id => setInspected(id ? { id, branch, step } : null)}
        onPickRegion={pick} hoverRegion={cube => {
          if (!canFocus) return null;
          const target = next(cube);
          return target.outline ?? target.world_bounds_m;
        }}
        regionBounds={outline ?? bounds ?? null}/>
      {pickedId && <div className="picked region-card" aria-live="polite"
        data-kind={address?.part_id ? "node" : address ? "entity" : "preview"} data-entity={pickedId}
        data-part={address?.part_id} data-depth={address?.depth} data-morton={address?.morton}>
        <div className="region-info">
          <strong>{pickedId}</strong>
          <small>{displayScope}{terminal && ` · ${terminal}`}{corner && ` · 世界下角 (${corner.map(formatMetres).join(", ")}) m`}</small>
          {address && <span>{pending ? "正在共享…" : "AI 共享选区"} · {branch} / 第 {step} 步</span>}
        </div>
        <div className="region-actions">
          {!pending && confirmed?.node?.state === "boundary" && confirmed.part_id != null &&
            confirmed.depth != null && confirmed.morton != null &&
            <LeafSurfaceButton entityId={confirmed.entity_id} partId={confirmed.part_id} branch={branch}
              step={step} depth={confirmed.depth} morton={confirmed.morton}/>}
          {address?.part_id && <button title="返回上一级选区" aria-label="返回上一级选区"
            disabled={!canFocus} onClick={up}><ChevronUp size={17}/></button>}
          <button title="选中整个物体进行编辑" aria-label="选中整个物体" disabled={!canEdit}
            onClick={() => selectEntity(pickedId)}><Scan size={14}/></button>
          <button title={address ? "清除共享选区" : "取消点选"} disabled={!!address && !canFocus}
            onClick={() => { setInspected(null); if (address && canFocus) commit(null); }}><X size={14}/></button>
        </div>
      </div>}
    </div>
  </>;
}
