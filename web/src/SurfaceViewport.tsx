import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import * as THREE from "three";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";
import { Scan, X } from "lucide-react";
import { LeafSurfaceButton } from "./LeafSurfaceView";
import { documentId } from "./documents";
import Scene from "./Scene";
import type { Cube, Vec3 } from "./replay";
import { matrix, type Pose } from "./pose";
import { callTool, type SharedRegion } from "./session";
import type { SurfaceRegion } from "./ProjectFindings";

type Member = { entity_id: string; part_id: string };
type Interval = { start_deg: number; end_deg: number; include_start: boolean; include_end: boolean };
interface MotionResult {
  pivot_m: Vec3; axis: Vec3; reference_angle_deg: number; angle_range_deg: [number, number];
  first_contact_deg: number | null; contact_intervals_deg: Interval[];
  overlap_intervals_deg: Interval[]; unresolved_intervals_deg: Interval[];
}
export interface RotationCall {
  id: number; branch: string; step: number; tip: number;
  args: Record<string, unknown> & { moving: Member[]; obstacles: Member[] };
  result?: MotionResult;
}

function completeMembers(value: unknown): value is Member[] {
  return Array.isArray(value) && value.length > 0 && value.every(member =>
    typeof member?.entity_id === "string" && typeof member?.part_id === "string");
}

interface RotationRecord {
  id: number; tool: string; status: string; source: string; source_message?: string;
  before?: {branch: string; head: number; tip: number};
  args?: Partial<RotationCall["args"]> & {branch?: string; step?: number};
  result?: Partial<MotionResult> & {branch?: string; step?: number};
}

function recordedMotion(result: RotationRecord["result"]): result is MotionResult {
  const vector = (value: unknown, n: number) => Array.isArray(value) && value.length === n && value.every(Number.isFinite);
  const intervals = (value: unknown) => Array.isArray(value) && value.every(item => item &&
    Number.isFinite(item.start_deg) && Number.isFinite(item.end_deg) &&
    typeof item.include_start === "boolean" && typeof item.include_end === "boolean");
  return !!result && vector(result.pivot_m, 3) && vector(result.axis, 3) && vector(result.angle_range_deg, 2) &&
    Number.isFinite(result.reference_angle_deg) && (result.first_contact_deg === null || Number.isFinite(result.first_contact_deg)) &&
    intervals(result.contact_intervals_deg) && intervals(result.overlap_intervals_deg) && intervals(result.unresolved_intervals_deg);
}

function rotationFromRecord(call?: RotationRecord): RotationCall | undefined {
  if (call?.tool !== "motion-check-rotation" || call.status !== "ok" || !call.before ||
      !completeMembers(call.args?.moving) || !completeMembers(call.args?.obstacles) || call.args?.omitted_fields) return;
  const branch = call.result?.branch ?? call.args.branch ?? call.before.branch;
  const step = call.result?.step ?? call.args.step ?? call.before.head;
  return { id: call.id, branch, step, tip: Math.max(step, call.before.tip),
    args: { ...call.args, moving: call.args.moving, obstacles: call.args.obstacles, branch, step },
    result: recordedMotion(call.result) ? call.result : undefined };
}

export async function readRotationCall(id: number): Promise<RotationCall> {
  const response = await fetch("/api/documents/" + encodeURIComponent(documentId) + "/calls?id=" + id,
    { cache: "no-store", signal: AbortSignal.timeout(10000) });
  if (!response.ok) throw new Error("无法读取转动查询记录。");
  const [call] = (await response.json()).calls;
  const motion = rotationFromRecord(call);
  if (!motion) throw new Error("这条记录没有可重放的完整转动参数。");
  return motion;
}

export function useLatestRotation(branch: string, step: number, enabled: boolean) {
  const [motion, setMotion] = useState<RotationCall>();
  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    const endpoint = "/api/documents/" + encodeURIComponent(documentId) + "/calls?";
    let timer: number;
    let legacy = false;
    let initialScanComplete = false;
    let highWater = 0;
    let latest: RotationCall | undefined;
    const running = new Set<number>();
    const get = (query: URLSearchParams) => fetch(endpoint + query, {
      cache: "no-store", signal: AbortSignal.any([controller.signal, AbortSignal.timeout(10000)]),
    });
    const accept = (row: RotationRecord) => {
      highWater = Math.max(highWater, row.id);
      if (row.tool !== "motion-check-rotation" ||
          (row.source === "browser" && row.source_message?.startsWith("重放工作台转动查询 #"))) return;
      if (row.status === "running") running.add(row.id);
      else running.delete(row.id);
      const next = rotationFromRecord(row);
      if (next && next.branch === branch && next.step === step && (!latest || next.id > latest.id)) latest = next;
    };
    // Older running servers expose only paged journal reads. Search backwards
    // once, then read new rows and revisit only unfinished rotation requests.
    const page = async (options: Record<string, string>): Promise<{
      calls: RotationRecord[]; next_before?: number; next_after?: number;
    }> => {
      const response = await get(new URLSearchParams(options));
      if (!response.ok) throw Error(String(response.status));
      return response.json();
    };
    const poll = async () => {
      try {
        if (!legacy) {
          const response = await get(new URLSearchParams({ scene: "rotation", branch, step: String(step) }));
          if (response.status === 400) legacy = true;
          else {
            if (!response.ok) throw Error(String(response.status));
            const data = await response.json();
            latest = rotationFromRecord(data.calls[0]);
          }
        }
        if (legacy) {
          for (const id of [...running]) (await page({id: String(id)})).calls.forEach(accept);
          if (!initialScanComplete) {
            let before: number | undefined;
            do {
              const data = await page({limit: "100", ...(before ? {before: String(before)} : {})});
              data.calls.forEach(accept);
              before = data.next_before;
            } while (before && !latest);
            initialScanComplete = true;
          } else {
            let more: number | undefined;
            do {
              const data = await page({order: "asc", after: String(highWater), limit: "100"});
              data.calls.forEach(accept);
              more = data.next_after;
            } while (more);
          }
        }
        if (!controller.signal.aborted) setMotion(prev => prev?.id === latest?.id ? prev : latest);
      } catch {
        // The session banner handles offline state. Keep the displayed snapshot and retry.
      } finally {
        if (!controller.signal.aborted) timer = window.setTimeout(poll, 1500);
      }
    };
    void poll();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [branch, step, enabled]);
  return enabled && motion?.branch === branch && motion.step === step ? motion : undefined;
}

function memberKey(member: Member) { return JSON.stringify([member.entity_id, member.part_id]); }
const staticCubes: Cube[] = [];
const ignorePick = () => {};
const noRegions: SurfaceRegion[] = [];
const regionColors = ["#789382", "#7496b3", "#c29463", "#9c89ad", "#5c988e", "#cd8170",
  "#90a163", "#787eaa", "#b9849d", "#b4a472", "#639ca5", "#b2866d", "#80877a", "#497b9c"];

interface Surface {
  root: THREE.Group; moving: THREE.Group; axis: THREE.Vector3;
  sweep: MotionResult | null; triangleCount: number; release: () => void;
  parts: Map<string, Set<string>>;
  setTranslucent: (entity: string | null, part: string | null) => void;
  selectRegion: (id: string) => void;
  setSelection: (ids: Set<string>) => void;
  setPreview: (poses: Map<string, THREE.Matrix4>) => void;
}

async function loadSurface(sessionId: string, branch: string, step: number, motion: RotationCall | undefined,
  regions: SurfaceRegion[]): Promise<Surface> {
  const members = motion && [...motion.args.moving, ...motion.args.obstacles];
  const entities = new Set(members?.map(m => m.entity_id));
  const selections = members ? Array.from(entities, entityId => ({entity_ids: [entityId],
    part_ids: members.filter(member => member.entity_id === entityId).map(member => member.part_id)})) : [{}];
  const envelope = { session_id: sessionId, source_message: "在工作台查看历史源曲面" };
  const [outputs, replay] = await Promise.all([
    Promise.all(selections.map(selected => callTool<{ content_base64: string }>("model-export-geometry",
      { ...selected, branch, step, surface: "source", mode: "parts" }, envelope, 120000))),
    motion && !motion.result ? callTool<MotionResult>("motion-check-rotation", motion.args, { ...envelope,
      backgroundSync: true, source_message: "重放工作台转动查询 #" + motion.id }, 120000) : undefined,
  ]);
  const sweep = motion?.result ?? replay?.result ?? null;
  const imported = new THREE.Group();
  for (const output of outputs) {
    const data = Uint8Array.from(atob(output.result.content_base64), c => c.charCodeAt(0));
    const glb = await new GLTFLoader().parseAsync(data.buffer, "");
    imported.add(glb.scene);
  }
  imported.rotation.x = Math.PI / 2;
  imported.updateMatrixWorld(true);
  const movingKeys = new Set(motion?.args.moving.map(memberKey));
  const fixedKeys = new Set(motion?.args.obstacles.map(memberKey));
  const found = new Set<string>();
  const root = new THREE.Group();
  root.userData.motion = !!sweep;
  const moving = new THREE.Group();
  const axis = new THREE.Vector3(...(sweep?.axis ?? [0, 0, 1])).normalize();
  const pivot = new THREE.Vector3(...(sweep?.pivot_m ?? [0, 0, 0]));
  moving.position.copy(pivot);
  root.add(moving);
  // Each GLB node retains the actual instance + part IDs even if its display name was escaped.
  const disposables = new Set<{ dispose: () => void }>();
  const parts = new Map<string, Set<string>>();
  const baseMeshes: THREE.Mesh[] = [];
  const originals = new Map<THREE.Mesh, THREE.Matrix4>();
  const overlays: { id: string; mesh: THREE.Mesh }[] = [];
  const materials: { entity: string; part: string | null; paint: THREE.MeshLambertMaterial;
    outline: THREE.LineSegments }[] = [];
  const release = () => disposables.forEach(resource => resource.dispose());
  let triangleCount = 0;
  imported.traverse(node => {
    if (!(node instanceof THREE.Mesh)) return;
    disposables.add(node.geometry);
    for (const material of Array.isArray(node.material) ? node.material : [node.material]) disposables.add(material);
    const span = node.userData.angrid?.triangle_sources?.[0];
    const key = span && memberKey(span);
    const rotates = movingKeys.has(key);
    if (sweep && !rotates && !fixedKeys.has(key)) return;
    found.add(key);
    const color = sweep ? (rotates ? 0x208977 : 0xc77e43) : 0x71a99c;
    if (!node.geometry.getAttribute("normal")) node.geometry.computeVertexNormals();
    const paint = new THREE.MeshLambertMaterial({ color, flatShading: true, side: THREE.DoubleSide });
    disposables.add(paint);
    const mesh = new THREE.Mesh(node.geometry, paint);
    mesh.applyMatrix4(node.matrixWorld);
    if (rotates) {
      mesh.position.sub(pivot);
      // The rotating parent supplies the pivot translation in world space.
      mesh.updateMatrix();
    }
    (rotates ? moving : root).add(mesh);
    baseMeshes.push(mesh);
    for (const [index, region] of regions.entries()) {
      if (region.entity_id !== span?.entity_id || region.part_id !== span?.part_id) continue;
      const geometry = new THREE.BufferGeometry();
      geometry.setAttribute("position", node.geometry.getAttribute("position"));
      geometry.setAttribute("normal", node.geometry.getAttribute("normal"));
      const subset: number[] = [];
      for (const face of region.face_ids) {
        const local = face - span.first_source_face;
        if (local < 0 || local >= span.triangle_count) continue;
        const start = (span.first_triangle + local) * 3;
        for (let j = start; j < start + 3; j++) subset.push(node.geometry.index?.getX(j) ?? j);
      }
      geometry.setIndex(subset);
      const material = new THREE.MeshLambertMaterial({color: regionColors[index % regionColors.length],
        side: THREE.DoubleSide, flatShading: true, polygonOffset: true, polygonOffsetFactor: -1, polygonOffsetUnits: -1});
      const overlay = new THREE.Mesh(geometry, material);
      overlay.applyMatrix4(node.matrixWorld);
      root.add(overlay);
      overlays.push({id: region.id, mesh: overlay});
      disposables.add(geometry);
      disposables.add(material);
    }
    const edges = new THREE.EdgesGeometry(node.geometry, 28);
    const line = new THREE.LineBasicMaterial({ color: 0x315951, transparent: true, opacity: .6 });
    disposables.add(edges);
    disposables.add(line);
    const outline = new THREE.LineSegments(edges, line);
    mesh.add(outline);
    if (typeof span?.entity_id === "string") {
      mesh.userData.entityId = span.entity_id;
      originals.set(mesh, mesh.matrix.clone());
      if (!parts.has(span.entity_id)) parts.set(span.entity_id, new Set());
      if (typeof span.part_id === "string") parts.get(span.entity_id)!.add(span.part_id);
      materials.push({ entity: span.entity_id, part: span.part_id ?? null, paint, outline });
    }
    triangleCount += (node.geometry.index?.count ?? node.geometry.getAttribute("position").count) / 3;
  });
  if (!triangleCount || members?.some(member => !found.has(memberKey(member)))) {
    release();
    throw new Error("历史快照缺少查询所引用的源部件。");
  }
  root.userData.framingKey = JSON.stringify([!!sweep, [...parts.keys()].sort()]);
  if (sweep) {
    const bounds = new THREE.Box3().setFromObject(root);
    const heights = [];
    for (const x of [bounds.min.x, bounds.max.x]) for (const y of [bounds.min.y, bounds.max.y])
      for (const z of [bounds.min.z, bounds.max.z]) heights.push(new THREE.Vector3(x,y,z).sub(pivot).dot(axis));
    const ends = [Math.min(...heights), Math.max(...heights)].map(t => pivot.clone().addScaledVector(axis, t));
    const points = new THREE.BufferGeometry().setFromPoints(ends);
    const material = new THREE.LineDashedMaterial({ color: 0x3364ac, dashSize: .05, gapSize: .035, depthTest: false });
    const line = new THREE.Line(points, material);
    line.computeLineDistances();
    line.renderOrder = 1;
    root.add(line);
    disposables.add(points);
    disposables.add(material);
  }
  function setTranslucent(entity: string | null, part: string | null) {
    for (const item of materials) {
      const translucent = item.entity === entity && (part === null || item.part === part);
      item.paint.transparent = translucent;
      item.paint.depthWrite = !translucent;
      item.paint.side = translucent ? THREE.FrontSide : THREE.DoubleSide;
      item.paint.opacity = translucent ? .16 : 1;
      item.paint.needsUpdate = true;
      item.outline.visible = !translucent;
    }
  }
  if (regions.some(region => overlays.filter(o => o.id === region.id)
    .reduce((sum, o) => sum + (o.mesh.geometry.index?.count ?? 0) / 3, 0) !== region.face_ids.length)) {
    release();
    throw new Error("标注中的部分源面与此快照不匹配。");
  }
  // Frame a complete surface partition from its most open side. For example, on
  // a three-wall enclosure the rear wall would otherwise hide the annotated parts.
  if (regions.length && regions.reduce((n, r) => n + r.face_ids.length, 0) === triangleCount && triangleCount < 100000) {
    const box = new THREE.Box3().setFromObject(root);
    const center = box.getCenter(new THREE.Vector3()), size = box.getSize(new THREE.Vector3());
    const ray = new THREE.Raycaster(), point = new THREE.Vector3();
    const dirs = [new THREE.Vector3(1, 0, 0), new THREE.Vector3(0, 1, 0),
      new THREE.Vector3(-1, 0, 0), new THREE.Vector3(0, -1, 0)];
    const scores = dirs.map(direction => {
      const extent = Math.abs(direction.dot(size));
      let depth = 0;
      for (const z of [.25, .55, .8]) {
        point.copy(center).addScaledVector(direction, extent * .55);
        point.z = box.min.z + size.z * z;
        ray.set(point, direction.clone().negate());
        const hit = ray.intersectObjects(baseMeshes, false)[0];
        depth += hit ? Math.min(1, hit.distance / extent) : 1;
      }
      return depth;
    });
    if (Math.max(...scores) - Math.min(...scores) > 1) {
      const front = dirs[scores.indexOf(Math.max(...scores))];
      root.userData.viewFrom = [front.x * 10 - front.y * 1.8, front.y * 10 + front.x * 1.8, 5.5];
    }
  }
  function selectRegion(id: string) {
    for (const mesh of baseMeshes) mesh.visible = !id;
    for (const overlay of overlays) overlay.mesh.visible = !id || overlay.id === id;
  }
  function setSelection(ids: Set<string>) {
    if (!sweep) for (const item of materials) {
      item.paint.color.setHex(ids.has(item.entity) ? 0x23957b : 0x96a5a3);
    }
  }
  function setPreview(poses: Map<string, THREE.Matrix4>) {
    for (const [mesh, original] of originals) {
      mesh.matrix.copy(original);
      const delta = poses.get(mesh.userData.entityId);
      if (delta) mesh.matrix.premultiply(delta);
      mesh.matrix.decompose(mesh.position, mesh.quaternion, mesh.scale);
    }
  }
  return { root, moving, axis, sweep, triangleCount, release, parts, setTranslucent, selectRegion, setSelection, setPreview };
}

function contains(interval: Interval, angle: number) {
  return (angle > interval.start_deg || (interval.include_start && angle === interval.start_deg))
    && (angle < interval.end_deg || (interval.include_end && angle === interval.end_deg));
}

const degrees = (angle: number) => angle.toFixed(1) + "°";
function rangeText(interval: Interval) {
  return (interval.include_start ? "[" : "(") + degrees(interval.start_deg) + ", " + degrees(interval.end_deg)
    + (interval.include_end ? "]" : ")");
}

function poseMatrix(pose: Pose) {
  const [a, b, c] = matrix(pose.axes), [x, y, z] = pose.translation;
  return new THREE.Matrix4().set(...a, x, ...b, y, ...c, z, 0, 0, 0, 1);
}

export default function SurfaceViewport({ sessionId, branch, step, cellSize, motion, empty, regions = noRegions,
  cubes, preview, focus, onPick, onSelect }: {
  sessionId: string; branch: string; step: number; cellSize: number; motion?: RotationCall; empty: boolean;
  regions?: SurfaceRegion[];
  cubes: Cube[]; preview?: Cube[]; focus?: SharedRegion | null;
  onPick?: (entity: string | null) => void; onSelect?: (entity: string) => void;
}) {
  const [model, setModel] = useState<Surface | null>(null);
  const [angle, setAngle] = useState(0);
  const [regionId, setRegionId] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const shown = useRef<Surface | null>(null);
  useEffect(() => () => shown.current?.release(), []);
  const [shell, setShell] = useState(() => {
    const query = new URLSearchParams(location.search);
    return { entity: query.get("translucent"), part: query.get("translucent_part") };
  });
  const shellValue = shell.entity ? JSON.stringify([shell.entity, shell.part]) : "";
  function chooseShell(value: string) {
    const [entity, part] = value ? JSON.parse(value) as [string, string | null] : [null, null];
    const url = new URL(location.href);
    url.searchParams.set("surface", "source");
    if (entity) url.searchParams.set("translucent", entity);
    else url.searchParams.delete("translucent");
    if (part) url.searchParams.set("translucent_part", part);
    else url.searchParams.delete("translucent_part");
    window.history.replaceState(window.history.state, "", url);
    setShell({ entity, part });
  }
  useEffect(() => {
    let retired = false;
    setError("");
    if (empty && !motion) {
      shown.current?.release();
      shown.current = null;
      setModel(null);
      setLoading(false);
      return;
    }
    setLoading(true);
    setRegionId("");
    loadSurface(sessionId, branch, step, motion, regions).then(next => {
      if (retired) { next.release(); return; }
      shown.current?.release();
      shown.current = next;
      setAngle(next.sweep?.first_contact_deg ?? next.sweep?.angle_range_deg[0] ?? 0);
      setModel(next);
      setLoading(false);
    }).catch(reason => {
      if (retired) return;
      shown.current?.release();
      shown.current = null;
      setModel(null);
      setError(String(reason));
      setLoading(false);
    });
    return () => { retired = true; };
  }, [sessionId, branch, step, motion, empty, regions]);

  const sweep = model?.sweep;
  const selected = useMemo(() => new Set(cubes.filter(c => c.selected).map(c => c.entityId ?? c.id)), [cubes]);
  const deltas = useMemo(() => {
    const transforms = new Map<string, THREE.Matrix4>();
    if (!preview || preview === cubes) return transforms;
    for (let i = 0; i < cubes.length; i++) {
      const saved = cubes[i], live = preview[i], id = saved.entityId ?? saved.id;
      if (saved.worldPose && live?.worldPose && saved.worldPose !== live.worldPose && !transforms.has(id)) {
        transforms.set(id, poseMatrix(live.worldPose).multiply(poseMatrix(saved.worldPose).invert()));
      }
    }
    return transforms;
  }, [preview, cubes]);
  useLayoutEffect(() => { model?.setSelection(selected); model?.setPreview(deltas); }, [model, selected, deltas]);
  const visualState = useMemo(() => ({ angle, shellValue, regionId, selected, deltas }),
    [angle, shellValue, regionId, selected, deltas]);
  useLayoutEffect(() => { model?.selectRegion(regionId); }, [model, regionId]);
  useLayoutEffect(() => { model?.setTranslucent(shell.entity, shell.part); }, [model, shell]);
  useLayoutEffect(() => {
    if (model && sweep) {
      model.moving.quaternion.setFromAxisAngle(model.axis, THREE.MathUtils.degToRad(angle - sweep.reference_angle_deg));
      model.root.updateMatrixWorld(true);
    }
  }, [model, sweep, angle]);
  const state = sweep && (sweep.overlap_intervals_deg.some(i => contains(i, angle)) ? "实体重叠"
    : sweep.contact_intervals_deg.some(i => contains(i, angle)) ? "接触"
    : sweep.unresolved_intervals_deg.some(i => contains(i, angle)) ? "未决" : "分离");
  const complete = sweep && !sweep.unresolved_intervals_deg.length;
  return <>
    <div className="region-tools source-caption"><strong>{motion ? "共轴转动回放" : "源曲面"}</strong>
      <span>{branch} · 第 {step} 步{loading ? " · 更新中" : model && " · " + model.triangleCount.toLocaleString() + " 个三角面"}</span>
      {model && model.parts.size > 0 && <label>半透明外壳
        <select value={shellValue} onChange={e => chooseShell(e.currentTarget.value)}>
          <option value="">无</option>
          {Array.from(model.parts, ([entity, parts]) => <optgroup key={entity} label={entity}>
            <option value={JSON.stringify([entity, null])}>{entity} 整件</option>
            {Array.from(parts, part => <option key={part} value={JSON.stringify([entity, part])}>{entity} / {part}</option>)}
          </optgroup>)}
        </select></label>}</div>
    {regions.length > 0 && <label className="region-legend">源面分区
      <select aria-label="源面分区" value={regionId} onChange={e => setRegionId(e.target.value)}>
        <option value="">全部 {regions.length} 个区域</option>
        {regions.map(r => <option key={r.id} value={r.id}>{r.label} · {r.face_ids.length} 面</option>)}
      </select></label>}
    <div className="view">
      {model ? <Scene cubes={staticCubes} inspected={null} onInspect={ignorePick} cellSize={cellSize}
        surface={model.root} surfaceAngle={visualState} regionBounds={sweep ? null : focus?.world_bounds_m}
        onPickSurface={!loading && !sweep ? onPick : undefined}/>
        : <p className="scene-error" role="status">{error || (empty ? "这一步没有实体。" : "正在读取历史源曲面…")}</p>}
      {focus && model && !sweep && !loading && <div className="picked region-card" aria-live="polite"
        data-kind={focus.kind} data-entity={focus.entity_id}>
        <div className="region-info"><strong>{focus.entity_id}</strong>
          <small>{focus.part_id ? `部件 ${focus.part_id} · 第 ${focus.depth} 层` : "整个物体"}</small>
          <span>AI 共享选区 · {branch} / 第 {step} 步</span></div>
        <div className="region-actions">
          {focus.node?.state === "boundary" && focus.part_id != null && focus.depth != null && focus.morton != null &&
            <LeafSurfaceButton branch={branch} step={step} entityId={focus.entity_id} partId={focus.part_id}
              depth={focus.depth} morton={focus.morton}/>}
          <button title="选中整个物体进行编辑" aria-label="选中整个物体" disabled={!onSelect}
            onClick={() => onSelect?.(focus.entity_id)}><Scan size={14}/></button>
          <button title="清除共享选区" disabled={!onPick} onClick={() => onPick?.(null)}><X size={14}/></button>
        </div>
      </div>}
    </div>
    {sweep && <section aria-label="转动查询回放" className="rotation-panel">
      <div className="rotation-slider"><label htmlFor="rotation-angle">转角</label>
        <input id="rotation-angle" type="range" min={sweep.angle_range_deg[0]} max={sweep.angle_range_deg[1]}
          step="any" value={angle} onChange={e => setAngle(e.currentTarget.valueAsNumber)}/>
        <output>{degrees(angle)}</output><strong data-relation={state}>{state}</strong></div>
      <div>首次接触 {sweep.first_contact_deg === null ? (complete ? "无" : "未决") :
        <button type="button" onClick={() => setAngle(sweep.first_contact_deg!)}>{degrees(sweep.first_contact_deg)}</button>}
        <span>重叠区间 {sweep.overlap_intervals_deg.map(rangeText).join("、") || (complete ? "无" : "未决")}</span></div>
      <small>青色为运动部件，橙色为障碍物，虚线为转轴。</small>
    </section>}
  </>;
}
