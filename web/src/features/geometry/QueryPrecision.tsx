import { useEffect, useState, type FormEvent } from "react";
import { Ruler } from "lucide-react";
import type { Frame, Vec3 } from "../../model/replay";
import { worldPoint } from "../../geometry/pose";
import { queryCubeClearance, querySceneDistance, type CubeClearanceResult, type SceneDistanceResult } from "../../api/session";

type Result = CubeClearanceResult | SceneDistanceResult;

function describeVerdict(result: Result): string {
  if ("entity_id" in result) {
    return { inside: "测点在方块内部", surface: "测点在方块表面", outside: "测点在方块外部" }[result.verdict];
  }
  if (result.metric === "point_to_occupied_union_distance") {
    return {
      inside_or_surface: "测点位于已知占据格内或格面上",
      outside: "测点位于已知占据格之外",
      undetermined: "测点与已知占据格的内外关系未决",
      empty: "场景没有已知占据格",
    }[result.verdict];
  }
  return {
    inside_or_surface: "测点位于场景实体内部或表面", outside: "测点在场景外部",
    undetermined: "场景内外关系未决", empty: "场景为空",
  }[result.verdict];
}

interface Props {
  sessionId: string;
  branch: string;
  step: number;
  cellSize: number;
  frame: Frame;
}

export function defaultPoint(frame: Frame, cellSize: number, id: string): Vec3 {
  const cube = frame.cubes.find(item => item.id === id);
  if (cube) {
    const center = (cube.localCorner ?? cube.corner).map(v => v + (cube.size ?? cellSize) / 2) as Vec3;
    return cube.worldPose ? worldPoint(cube.worldPose, center) : center;
  }
  const selectedBounds = id ? frame.geometryBounds?.[id] : undefined;
  if (selectedBounds) return selectedBounds.min.map((value, axis) =>
    (value + selectedBounds.max[axis]) / 2) as Vec3;
  const bounds = frame.selection.map(entityId => frame.geometryBounds?.[entityId])
    .filter((item): item is NonNullable<typeof item> => item !== undefined);
  if (bounds.length) {
    const minimum: Vec3 = [Infinity, Infinity, Infinity];
    const maximum: Vec3 = [-Infinity, -Infinity, -Infinity];
    for (const item of bounds) {
      minimum.forEach((value, axis) => {
        minimum[axis] = Math.min(value, item.min[axis]);
        maximum[axis] = Math.max(maximum[axis], item.max[axis]);
      });
    }
    return minimum.map((value, axis) => (value + maximum[axis]) / 2) as Vec3;
  }
  return [0, 0, 0];
}

export default function QueryPrecision({ sessionId, branch, step, cellSize, frame }: Props) {
  const exactEntities = frame.selection.filter(id =>
    frame.cubes.some(cube => cube.entityId === id && cube.partId === undefined));
  const hasImportedGeometry = frame.cubes.some(cube => cube.partId !== undefined);
  const [entityId, setEntityId] = useState(exactEntities[0] ?? "");
  const [point, setPoint] = useState(["0", "0", "0"]);
  const [epsilonMm, setEpsilonMm] = useState("0.1");
  const [maxCells, setMaxCells] = useState("2048");
  const [result, setResult] = useState<Result | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const selected = exactEntities.includes(entityId) ? entityId : exactEntities[0] ?? "";
    setEntityId(selected);
    const worldPoint = defaultPoint(frame, cellSize, selected);
    setPoint(worldPoint.map(value => String(+value.toFixed(6))));
    setResult(null);
  }, [branch, step, frame, cellSize]);

  const pointMeters = point.map(Number) as Vec3;
  const epsilon = Number(epsilonMm) / 1000;
  const cellBudget = Number(maxCells);
  const valid = (!entityId || exactEntities.includes(entityId)) &&
    point.every(value => value.trim() !== "") && pointMeters.every(Number.isFinite) &&
    Number.isFinite(epsilon) && epsilon > 0 && Number.isInteger(cellBudget) &&
    cellBudget >= 1 && cellBudget <= 1_000_000;

  async function run(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!valid || busy) return;
    setBusy(true);
    setError("");
    setResult(null);
    try {
      setResult(entityId
        ? await queryCubeClearance(sessionId, branch, step, entityId, pointMeters, epsilon, cellBudget)
        : await querySceneDistance(sessionId, branch, step, pointMeters, epsilon, cellBudget,
            hasImportedGeometry ? undefined : "exact_v1_cube"));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      setBusy(false);
    }
  }

  return <section className="precision-controls" aria-label="本次查询精度">
    <h3><Ruler size={15}/>单次几何查询</h3>
      <p className="precision-note">{hasImportedGeometry
        ? "导入模型按已知占据格测距。包含开放网格时，结果不判定其封闭体积。"
        : "容差只随本次测量提交，不改显示档位或世界。"}</p>
    <form onSubmit={run}>
      <label className="precision-field">查询范围
        <select aria-label="查询目标方块" disabled={busy} value={entityId}
          onChange={event => { setEntityId(event.target.value); setResult(null); }}>
          <option value="">整个场景</option>
          {exactEntities.map(id => <option key={id} value={id}>{id}</option>)}
        </select>
      </label>
      <fieldset disabled={busy}>
        <legend>测点（世界坐标，米）</legend>
        <div className="offsets">{["X", "Y", "Z"].map((axis, index) =>
          <label key={axis}>{axis}<input aria-label={`测点 ${axis}（米）`} type="number" step="any" required
            value={point[index]} onChange={event => { setPoint(point.map((value, i) =>
              i === index ? event.target.value : value)); setResult(null); }}/></label>)}</div>
      </fieldset>
      <label className="precision-field">区间容差（毫米）
        <input aria-label="本次计算容差（毫米）" type="number" min="0.000000001" step="any" required
          value={epsilonMm} onChange={event => { setEpsilonMm(event.target.value); setResult(null); }}/>
      </label>
      <label className="precision-field">节点预算
        <input aria-label="本次计算节点预算" type="number" min="1" max="1000000" step="1" required
          value={maxCells} onChange={event => { setMaxCells(event.target.value); setResult(null); }}/>
      </label>
      <button disabled={!valid || busy} type="submit">{busy ? "正在计算…" : "执行本次查询"}</button>
    </form>
    {error && <p className="precision-result" role="alert">{error}</p>}
    {result && <div className="precision-result" role="status">
      <strong>{describeVerdict(result)}</strong>
      <span>距离区间 {"interval_m" in result && result.interval_m
        ? `[${(result.interval_m[0] * 1000).toFixed(4)}, ${(result.interval_m[1] * 1000).toFixed(4)}] mm`
        : "不可用"}</span>
        <small>世界 v{result.world_version} · {result.visited_nodes} 个节点 ·
        {result.met_tolerance ? "达到本次容差" : "未达到本次容差"} · {result.stop_reason}
        {"source_volume_classification" in result && result.source_volume_classification === "unknown_if_open_mesh"
          ? " · 开放网格的体内外分类未知" : ""}
        {"source_volume_classification" in result && result.source_volume_classification === "unknown_volume"
          ? " · 部分网格缺少可靠的材料体积证据" : ""}
        {"evidence" in result && "preprocessing_nodes" in result.evidence
          ? ` · 预处理 ${result.evidence.preprocessing_nodes} 个节点` : ""}</small>
    </div>}
  </section>;
}
