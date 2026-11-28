import { useState } from "react";
import type { Bounds } from "../../geometry/regionPicking";
import type { ToolAction } from "../../api/session";

interface Props {
  entityId: string;
  partId: string;
  depth: number;
  bounds: Bounds;
  width: number;
  version: number;
  disabled?: boolean;
  act: (tool: ToolAction, args: Record<string, unknown>, message?: string) => Promise<void>;
}

export function RefineLeaf({ entityId, partId, depth, bounds, width, version, disabled, act }: Props) {
  const [requested, setRequested] = useState(1);
  const max = Math.min(6, 17 - depth);
  if (max < 1) return null;
  const levels = Math.min(requested, max);
  const target = width / 2 ** levels;
  const metres = Number(target.toPrecision(7)).toString();
  function refine() {
    // The tool takes a closed box. This inset excludes the neighbouring leaves
    // and still intersects every descendant of this leaf down to the target.
    const region = [bounds.min.map(v => v + target / 4), bounds.max.map(v => v - target / 4)];
    void act("geometry-refine-region", { entity_id: entityId, part_id: partId, base_version: version,
      region_m: region, target_cell_size_m: target, max_child_tests: 65536, max_triangle_tests: 1000000 },
      `细化 ${partId} 的选中叶格至 D${depth + levels}（${metres} m）`);
  }
  return <span className="refine-leaf">
    <select aria-label="选中叶格递归层数" value={levels} onChange={e => setRequested(Number(e.target.value))}>
      {Array.from({ length: max }, (_, i) => <option key={i} value={i+1}>递归 {i+1} 层</option>)}
    </select>
    <button type="button" disabled={disabled} onClick={refine}
      title={`保存选中格内的细化结果，目标边长 ${metres} m（D${depth + levels}）`}>
      {levels === 1 ? "细化此格一层" : `细化此格至 ${metres} m`}
    </button>
  </span>;
}
