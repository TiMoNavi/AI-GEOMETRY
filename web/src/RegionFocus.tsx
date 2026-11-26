import { useMemo, useState } from "react";
import { ChevronUp, MousePointer2, Scan, X } from "lucide-react";
import Scene from "./Scene";
import { nextPickRegion, type RegionAddress } from "./regionPicking";
import type { Cube, Ghost } from "./replay";
import type { RegionRequest, SharedRegion } from "./session";

interface Props {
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
  shared, draft, showSnapshot, publish, selectEntity }: Props) {
  const [requestedDepth, setRequestedDepth] = useState<number | null>(null);
  const [inspected, setInspected] = useState<{ id: string; branch: string; step: number } | null>(null);
  const confirmed = showSnapshot && shared?.branch === branch && shared.step === step && shared.world_version === version
    ? shared : null;
  const pending = showSnapshot && draft?.branch === branch && draft.step === step ? draft : null;
  const address = pending ? pending.address : confirmed && addressOf(confirmed);
  const bounds = pending ? pending.preview?.world_bounds_m : confirmed?.world_bounds_m;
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
  const width = bounds && address?.part_id ? formatMetres(bounds.max[0] - bounds.min[0]) : null;
  const displayScope = address?.part_id
    ? `部件 ${address.part_id} · 第 ${address.depth} 层 · 边长 ${width ?? "…"} m`
    : address ? "整个物体" : "本地查看";
  const states: Record<string, string> = { solid: "实心叶格", boundary: "边界叶格", unknown: "未知区域", empty: "空区域" };
  const terminal = !pending && confirmed?.node && states[confirmed.node.state];

  return <>
    <div className="region-tools">
      <label><MousePointer2 size={14}/>选区粒度
        <input aria-label="选区粒度" type="range" min="0" max={maxDepth} step="1" value={depth} aria-valuetext={depthLabel}
          disabled={!maxDepth} onChange={event => setRequestedDepth(Number(event.target.value))}/>
        <output>{depthLabel}</output>
      </label>
      <span>{maxDepth ? "点选物体，在框内继续点选局部" : "点选物体"}</span>
    </div>
    <div className="view">
      <Scene cubes={cubes} cellSize={cellSize} ghosts={ghosts}
        inspected={localPreview && picked ? picked.id : null}
        onInspect={id => setInspected(id ? { id, branch, step } : null)}
        onPickRegion={pick} hoverRegion={cube => canFocus ? next(cube).world_bounds_m : null}
        regionBounds={bounds ?? null}/>
      {pickedId && <div className="picked region-card" aria-live="polite"
        data-kind={address?.part_id ? "node" : address ? "entity" : "preview"} data-entity={pickedId}
        data-part={address?.part_id} data-depth={address?.depth} data-morton={address?.morton}>
        <div className="region-info">
          <strong>{pickedId}</strong>
          <small>{displayScope}{terminal && ` · ${terminal}`}{corner && ` · 世界下角 (${corner.map(formatMetres).join(", ")}) m`}</small>
          {address && <span>{pending ? "正在共享…" : "AI 共享选区"} · {branch} / 第 {step} 步</span>}
        </div>
        <div className="region-actions">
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
