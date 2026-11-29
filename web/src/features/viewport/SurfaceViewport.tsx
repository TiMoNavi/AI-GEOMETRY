import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import * as THREE from "three";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";
import { Scan, X } from "lucide-react";
import { LeafSurfaceButton } from "./LeafSurfaceView";
import { documentId } from "../../api/documents";
import Scene from "./Scene";
import type { Cube, Vec3 } from "../../model/replay";
import { matrix, type Pose } from "../../geometry/pose";
import { callTool, type SharedRegion } from "../../api/session";
import type { SurfaceRegion } from "../history/ProjectFindings";
import type { TranslationPath, VisualizationReceipt, VisualizationInterval, VisualizationTarget } from "../../model/visualization";
import { pathEvidence, pathOffset } from "../history/translationReview";
import { useTranslationPlayback } from "./translationPlayback";

type Member = { entity_id: string; part_id: string };
type Interval = VisualizationInterval;
interface ContactIntervals {
  contact_intervals_deg: Interval[]; overlap_intervals_deg: Interval[]; unresolved_intervals_deg: Interval[];
  complete?: boolean;
}
interface MotionPair extends ContactIntervals { moving: Member; obstacle: Member }
interface MotionResult extends ContactIntervals {
  pivot_m: Vec3; axis: Vec3; reference_angle_deg: number; angle_range_deg: [number, number];
  first_contact_deg: number | null; pairs?: MotionPair[];
}
export interface RotationCall {
  id: number; branch: string; step: number; tip: number;
  focus_angle_deg?: number;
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
  visualization?: VisualizationReceipt;
}

/**
 * Geometry export is immutable for a historical snapshot. Keep the encoded
 * result and the parsed source scene separately so changing replay steps does
 * not repeat the network request or GLTF parse on the critical path.
 */
interface GeometryBufferEntry {
  buffer: ArrayBuffer;
  bytes: number;
  used: number;
}

interface ParsedSceneEntry {
  scene: THREE.Group;
  bytes: number;
  refs: number;
  used: number;
}

const geometryBuffers = new Map<string, GeometryBufferEntry>();
const parsedScenes = new Map<string, ParsedSceneEntry>();
const pendingGeometry = new Map<string, Promise<ArrayBuffer>>();
const pendingScenes = new Map<string, Promise<ParsedSceneEntry>>();
let geometryBytes = 0;
let sceneBytes = 0;
let cacheClock = 0;
const maxGeometryBytes = 96 * 1024 * 1024;
const maxParsedScenes = 8;

function geometryKey(sessionId: string, branch: string, step: number,
  selected: {entity_ids?: string[]; part_ids?: string[]}): string {
  return JSON.stringify([sessionId, branch, step,
    [...(selected.entity_ids ?? [])].sort(), [...(selected.part_ids ?? [])].sort()]);
}

function disposeParsedScene(entry: ParsedSceneEntry) {
  const geometries = new Set<THREE.BufferGeometry>();
  const materials = new Set<THREE.Material>();
  entry.scene.traverse(node => {
    if (!(node instanceof THREE.Mesh)) return;
    geometries.add(node.geometry);
    for (const material of Array.isArray(node.material) ? node.material : [node.material]) materials.add(material);
  });
  geometries.forEach(geometry => geometry.dispose());
  materials.forEach(material => material.dispose());
}

function disposeSceneInstance(scene: THREE.Object3D) {
  const geometries = new Set<THREE.BufferGeometry>();
  const materials = new Set<THREE.Material>();
  scene.traverse(node => {
    if (!(node instanceof THREE.Mesh)) return;
    geometries.add(node.geometry);
    for (const material of Array.isArray(node.material) ? node.material : [node.material]) materials.add(material);
  });
  geometries.forEach(geometry => geometry.dispose());
  materials.forEach(material => material.dispose());
}

function trimGeometryBuffers() {
  while (geometryBytes > maxGeometryBytes && geometryBuffers.size > 1) {
    const oldest = [...geometryBuffers.entries()].sort((a, b) => a[1].used - b[1].used)[0];
    geometryBuffers.delete(oldest[0]);
    geometryBytes -= oldest[1].bytes;
  }
}

function trimParsedScenes() {
  while (parsedScenes.size > maxParsedScenes) {
    const candidate = [...parsedScenes.entries()]
      .filter(([, entry]) => entry.refs === 0)
      .sort((a, b) => a[1].used - b[1].used)[0];
    if (!candidate) return;
    parsedScenes.delete(candidate[0]);
    sceneBytes -= candidate[1].bytes;
    disposeParsedScene(candidate[1]);
  }
}

async function fetchGeometryBuffer(key: string, args: Record<string, unknown>, sessionId: string): Promise<ArrayBuffer> {
  const cached = geometryBuffers.get(key);
  if (cached) {
    cached.used = ++cacheClock;
    return cached.buffer.slice(0);
  }
  const pending = pendingGeometry.get(key);
  if (pending) return (await pending).slice(0);
  const request = callTool<{content_base64: string}>("model-export-geometry", args, {
    session_id: sessionId,
    source_message: "预加载历史回放几何",
    backgroundSync: true,
  }, 120000).then(output => {
    const encoded = output.result.content_base64;
    if (typeof encoded !== "string" || !encoded) throw new Error("几何导出没有返回 GLB");
    const buffer = Uint8Array.from(atob(encoded), character => character.charCodeAt(0)).buffer;
    geometryBuffers.set(key, {buffer, bytes: buffer.byteLength, used: ++cacheClock});
    geometryBytes += buffer.byteLength;
    trimGeometryBuffers();
    return buffer;
  }).finally(() => pendingGeometry.delete(key));
  pendingGeometry.set(key, request);
  return (await request).slice(0);
}

async function acquireParsedScene(key: string, args: Record<string, unknown>, sessionId: string) {
  let entry = parsedScenes.get(key);
  if (!entry) {
    let pending = pendingScenes.get(key);
    if (!pending) {
      pending = fetchGeometryBuffer(key, args, sessionId).then(buffer => new GLTFLoader().parseAsync(buffer, ""))
        .then(glb => {
          const scene = glb.scene as THREE.Group;
          scene.updateMatrixWorld(true);
          const next: ParsedSceneEntry = {scene, bytes: geometryBuffers.get(key)?.bytes ?? 0, refs: 0, used: ++cacheClock};
          parsedScenes.set(key, next);
          sceneBytes += next.bytes;
          return next;
        }).finally(() => pendingScenes.delete(key));
      pendingScenes.set(key, pending);
    }
    entry = await pending;
  }
  entry.refs += 1;
  entry.used = ++cacheClock;
  trimParsedScenes();
  // Object3D.clone shares geometry and materials. Clone those resources for
  // the display instance because loadSurface annotates and disposes them.
  const scene = entry.scene.clone(true) as THREE.Group;
  scene.traverse(node => {
    if (!(node instanceof THREE.Mesh)) return;
    node.geometry = node.geometry.clone();
    node.material = Array.isArray(node.material)
      ? node.material.map(material => material.clone()) : node.material.clone();
  });
  scene.updateMatrixWorld(true);
  let released = false;
  return {scene, release: () => {
    if (released) return;
    released = true;
    entry!.refs = Math.max(0, entry!.refs - 1);
    trimParsedScenes();
  }};
}

async function preloadSurfaceGeometry(sessionId: string, branch: string, step: number,
  motion?: RotationCall) {
  const members = motion && [...motion.args.moving, ...motion.args.obstacles];
  const entities = new Set(members?.map(member => member.entity_id));
  const selections: {entity_ids?: string[]; part_ids?: string[]}[] = members
    ? Array.from(entities, entityId => ({entity_ids: [entityId],
      part_ids: members.filter(member => member.entity_id === entityId).map(member => member.part_id)})) : [{}];
  await Promise.all(selections.map(selected => {
    const key = geometryKey(sessionId, branch, step, selected);
    return acquireParsedScene(key, { ...selected, branch, step, surface: "source", mode: "parts" }, sessionId)
      .then(asset => { disposeSceneInstance(asset.scene); asset.release(); });
  }));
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
  const receipt = call?.visualization;
  if (call && receipt?.motion && receipt.snapshot) {
    const {branch, step} = receipt.snapshot;
    const saved = receipt.motion;
    return {id: call.id, branch, step, tip: Math.max(step, call.before?.tip ?? step),
      args: {...saved, branch, step}, result: saved, focus_angle_deg: receipt.focus_angle_deg ?? saved.focus_angle_deg};
  }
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
const relationStyles = {
  overlap: {label: "实体重叠", color: 0xdc2626, edge: 0x991b1b, priority: 3},
  contact: {label: "接触", color: 0xf59e0b, edge: 0xb45309, priority: 2},
  unresolved: {label: "未决", color: 0x818cf8, edge: 0x4338ca, priority: 1},
  clear: {label: "分离", color: 0x208977, edge: 0x315951, priority: 0},
};
type Relation = keyof typeof relationStyles;
function relationAt(intervals: ContactIntervals, angle: number): Relation {
  if (intervals.overlap_intervals_deg.some(i => contains(i, angle))) return "overlap";
  if (intervals.contact_intervals_deg.some(i => contains(i, angle))) return "contact";
    if (intervals.unresolved_intervals_deg.some(i => contains(i, angle)) ||
      (intervals.complete !== true && !intervals.unresolved_intervals_deg.length)) return "unresolved";
  return "clear";
}
const regionColors = ["#789382", "#7496b3", "#c29463", "#9c89ad", "#5c988e", "#cd8170",
  "#90a163", "#787eaa", "#b9849d", "#b4a472", "#639ca5", "#b2866d", "#80877a", "#497b9c"];

interface Surface {
  root: THREE.Group; moving: THREE.Group; axis: THREE.Vector3;
  motionId?: number; branch: string; step: number;
  sweep: MotionResult | null; triangleCount: number; release: () => void;
  parts: Map<string, Set<string>>;
  setTranslucent: (entity: string | null, part: string | null) => void;
  selectRegion: (id: string) => void;
  setSelection: (ids: Set<string>, path?: TranslationPath) => void;
  setPreview: (poses: Map<string, THREE.Matrix4>, path?: TranslationPath, t?: number) => void;
  setAngle: (angle: number, relations: Map<string, Relation>) => void;
}

async function loadSurface(sessionId: string, branch: string, step: number, motion: RotationCall | undefined,
  regions: SurfaceRegion[]): Promise<Surface> {
  const members = motion && [...motion.args.moving, ...motion.args.obstacles];
  const entities = new Set(members?.map(m => m.entity_id));
  const selections: {entity_ids?: string[]; part_ids?: string[]}[] = members
    ? Array.from(entities, entityId => ({entity_ids: [entityId],
      part_ids: members.filter(member => member.entity_id === entityId).map(member => member.part_id)})) : [{}];
  const activityGroupId = crypto.randomUUID();
  const envelope = { session_id: sessionId, activityKind: "visualization" as const, activityGroupId };
  const [assets, replay] = await Promise.all([
    Promise.all(selections.map(selected => {
      const key = geometryKey(sessionId, branch, step, selected);
      return acquireParsedScene(key, { ...selected, branch, step, surface: "source", mode: "parts" }, sessionId)
        .then(asset => { asset.release(); return asset.scene; });
    })),
    motion && !motion.result ? callTool<MotionResult>("motion-check-rotation", motion.args, { ...envelope,
      backgroundSync: true, source_message: `补全 ${branch} 第 ${step} 步的转动回放` }, 120000) : undefined,
  ]);
  const sweep = motion?.result ?? replay?.result ?? null;
  const imported = new THREE.Group();
  for (const scene of assets) imported.add(scene);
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
    outline: THREE.LineSegments; mesh: THREE.Mesh; box?: THREE.Box3Helper }[] = [];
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
    const color = sweep ? (rotates ? 0x208977 : 0x84929e) : 0x71a99c;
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
      mesh.userData.partId = span.part_id;
      originals.set(mesh, mesh.matrix.clone());
      if (!parts.has(span.entity_id)) parts.set(span.entity_id, new Set());
      if (typeof span.part_id === "string") parts.get(span.entity_id)!.add(span.part_id);
      let box: THREE.Box3Helper | undefined;
      if (sweep) {
        box = new THREE.Box3Helper(new THREE.Box3(), 0x315951);
        const edge = box.material as THREE.LineBasicMaterial;
        edge.depthTest = false;
        edge.depthWrite = false;
        box.renderOrder = 8;
        box.visible = false;
        root.add(box);
        disposables.add(box.geometry);
        disposables.add(edge);
      }
      materials.push({ entity: span.entity_id, part: span.part_id ?? null, paint, outline, mesh, box });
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
  function matches(target: VisualizationTarget, entity: string, part?: string | null) {
    return target.entity_id === entity && (target.part_id == null || target.part_id === part);
  }
  function setSelection(ids: Set<string>, path?: TranslationPath) {
    if (!sweep) for (const item of materials) {
      let color = ids.has(item.entity) ? 0x23957b : 0x96a5a3;
      if (path) {
        color = 0xc3c9cb;
        if (matches(path.moving, item.entity, item.part)) color = 0x208977;
        else if (matches(path.fixed, item.entity, item.part)) color = 0x84929e;
      }
      item.paint.color.setHex(color);
    }
  }
  function setPreview(poses: Map<string, THREE.Matrix4>, path?: TranslationPath, t = 0) {
    const offset = path && new THREE.Matrix4().makeTranslation(...pathOffset(path, t));
    for (const [mesh, original] of originals) {
      mesh.matrix.copy(original);
      const delta = path ? (matches(path.moving, mesh.userData.entityId, mesh.userData.partId) ? offset : undefined) :
        poses.get(mesh.userData.entityId);
      if (delta) mesh.matrix.premultiply(delta);
      mesh.matrix.decompose(mesh.position, mesh.quaternion, mesh.scale);
    }
  }
  function setAngle(angle: number, relations: Map<string, Relation>) {
    if (!sweep) return;
    moving.quaternion.setFromAxisAngle(axis, THREE.MathUtils.degToRad(angle - sweep.reference_angle_deg));
    root.updateMatrixWorld(true);
    for (const {entity, part, paint, mesh, outline, box} of materials) {
      if (!box || !part) continue;
      const key = memberKey({entity_id: entity, part_id: part});
      const relation = relations.get(key);
      const highlighted = relation !== undefined && relation !== "clear";
      const style = relationStyles[relation ?? "clear"];
      paint.color.setHex(highlighted ? style.color : movingKeys.has(key) ? 0x208977 : 0x84929e);
      paint.emissive.setHex(highlighted ? style.edge : 0x000000);
      paint.emissiveIntensity = highlighted ? .2 : 0;
      (outline.material as THREE.LineBasicMaterial).color.setHex(highlighted ? style.edge : 0x315951);
      box.visible = highlighted;
      if (highlighted) {
        box.box.setFromObject(mesh);
        (box.material as THREE.LineBasicMaterial).color.setHex(style.edge);
      }
    }
  }
  return {root, moving, axis, sweep, motionId: motion?.id, branch, step, triangleCount, release, parts,
    setTranslucent, selectRegion, setSelection, setPreview, setAngle};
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
  cubes, preview, focus, onPick, onSelect, visualization, onReviewReady, prefetchStep,
  sequencePlaying, flash = false, onSequencePlaying, onPathEndDrawn, videoSweep, onVideoSweepEnd }: {
  sessionId: string; branch: string; step: number; cellSize: number; motion?: RotationCall; empty: boolean;
  regions?: SurfaceRegion[];
  cubes: Cube[]; preview?: Cube[]; focus?: SharedRegion | null;
  onPick?: (entity: string | null) => void; onSelect?: (entity: string) => void;
  visualization?: VisualizationReceipt | null;
  onReviewReady?: (receipt: VisualizationReceipt, issue?: string) => void;
  prefetchStep?: number;
  sequencePlaying?: boolean;
  flash?: boolean;
  onSequencePlaying?: (play: boolean) => void;
  onPathEndDrawn?: (receipt: VisualizationReceipt | null) => void;
  videoSweep?: {callId: number; token: number};
  onVideoSweepEnd?: (token: number, issue?: string) => void;
}) {
  const [model, setModel] = useState<Surface | null>(null);
  const [angle, setAngle] = useState(0);
  const [manualSweep, setManualSweep] = useState<number | null>(null);
  const [replaySweep, setReplaySweep] = useState(0);
  const [rotating, setRotating] = useState(false);
  const [regionId, setRegionId] = useState("");
  const [failure, setFailure] = useState<{motion?: RotationCall; branch: string; step: number; message: string} | null>(null);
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
    setFailure(null);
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
      setAngle(motion?.focus_angle_deg ?? next.sweep?.first_contact_deg ?? next.sweep?.angle_range_deg[0] ?? 0);
      setModel(next);
      setLoading(false);
    }).catch(reason => {
      if (retired) return;
      shown.current?.release();
      shown.current = null;
      setModel(null);
      setFailure({motion, branch, step, message: String(reason)});
      setLoading(false);
    });
    return () => { retired = true; };
  }, [sessionId, branch, step, motion, empty, regions]);

  // Warm the next historical snapshot once the current scene is available. A
  // failed prefetch is intentionally ignored because the requested step may
  // disappear when a live branch advances or switches.
  useEffect(() => {
    if (empty || !model || model.branch !== branch || model.step !== step ||
        prefetchStep == null || prefetchStep <= step) return;
    let active = true;
    // The next step may have a different rotation query. Warm its complete
    // source scene so the cache key cannot accidentally reuse the current
    // step's moving/obstacle subset.
    const timer = window.setTimeout(() => {
      void preloadSurfaceGeometry(sessionId, branch, prefetchStep).catch(() => {
        if (active) return;
      });
    }, 120);
    return () => { active = false; window.clearTimeout(timer); };
  }, [sessionId, branch, step, prefetchStep, empty, model]);

  const currentModel = model?.branch === branch && model.step === step && model.motionId === motion?.id ? model : null;
  const sweep = currentModel?.sweep;
  const atSnapshot = visualization?.snapshot?.branch === branch && visualization.snapshot.step === step;
  const review = atSnapshot && (visualization?.translation_path || (visualization?.motion && visualization.motion.call_id === motion?.id))
    ? visualization : null;
  const path = review?.translation_path;
  const missingTarget = path && currentModel && [path.moving, path.fixed].find(target =>
    !currentModel.parts.has(target.entity_id) || (target.part_id && !currentModel.parts.get(target.entity_id)?.has(target.part_id)));
  const error = failure?.branch === branch && failure.step === step && failure.motion === motion ? failure.message :
    missingTarget ? "历史曲面缺少路径目标 " + (missingTarget.part_id ?? missingTarget.entity_id) : "";
  const recordToken = videoSweep?.token, recordCall = videoSweep?.callId;
  const videoEnd = useRef(onVideoSweepEnd);
  videoEnd.current = onVideoSweepEnd;
  const finishedToken = useRef<number | undefined>(undefined);
  const activeRotation = useRef<{sweep: MotionResult; token: number | undefined; angle: number} | null>(null);
  const historyRotation = !!review?.motion && sequencePlaying === true;
  const runRotation = recordToken !== undefined ? recordCall === motion?.id :
    historyRotation || (manualSweep !== null && manualSweep === motion?.id);
  useEffect(() => {
    if (recordToken === undefined || finishedToken.current === recordToken) return;
    function fail(message: string) {
      if (recordToken !== undefined && finishedToken.current !== recordToken) {
        finishedToken.current = recordToken;
        videoEnd.current?.(recordToken, message);
      }
    }
    if (recordCall === motion?.id && (error || !motion?.result)) {
      fail(error || "回执未保存转动查询结果");
      return;
    }
    if (!sweep || recordCall !== motion?.id) {
      const timeout = window.setTimeout(() => fail("未能加载该次转动检查的曲面与角度回执"), 30000);
      return () => window.clearTimeout(timeout);
    }
  }, [recordToken, recordCall, motion, sweep, error]);
  useEffect(() => {
    if (!sweep || !runRotation || error || (recordToken !== undefined && finishedToken.current === recordToken)) {
      setRotating(false);
      return;
    }
    const [start, end] = sweep.angle_range_deg;
    const first = sweep.first_contact_deg;
    const stop = first !== null && first >= start && first <= end ? first : end;
    const previous = activeRotation.current;
    const from = previous?.sweep === sweep && previous.token === recordToken ? previous.angle : start;
    activeRotation.current = {sweep, token: recordToken, angle: from};
    setAngle(from);
    setRotating(true);
    const filming = recordToken !== undefined;
    const duration = filming ? 3200 : flash ? 170 : 1900;
    const startTime = performance.now() + (filming && from === start ? 400 : 0);
    const remaining = stop === start ? 0 : duration * Math.abs((stop - from) / (stop - start));
    let frame = 0, hold = 0;
    function tick(now: number) {
      const fraction = remaining ? Math.max(0, Math.min(1, (now - startTime) / remaining)) : 1;
      const next = fraction === 1 ? stop : from + (stop - from) * fraction;
      if (activeRotation.current) activeRotation.current.angle = next;
      setAngle(next);
      if (fraction < 1) frame = requestAnimationFrame(tick);
      else {
        setRotating(false);
        if (filming) hold = window.setTimeout(() => {
          finishedToken.current = recordToken;
          videoEnd.current?.(recordToken);
        }, 1200);
        else setManualSweep(null);
      }
    }
    frame = requestAnimationFrame(tick);
    return () => { cancelAnimationFrame(frame); window.clearTimeout(hold); };
  }, [sweep, runRotation, recordToken, flash, error, replaySweep]);
  function inspectAngle(next: number) {
    if (recordToken !== undefined) return;
    if (sequencePlaying) onSequencePlaying?.(false);
    setManualSweep(null);
    activeRotation.current = sweep ? {sweep, token: undefined, angle: next} : null;
    setAngle(next);
  }
  function playSweep() {
    if (!motion || !sweep) return;
    if (rotating) { inspectAngle(angle); return; }
    activeRotation.current = null;
    setReplaySweep(replay => replay + 1);
    if (sequencePlaying !== undefined) onSequencePlaying?.(true);
    else setManualSweep(motion.id);
  }
  const cursor = useTranslationPlayback(path, !!currentModel && !error, sequencePlaying, flash, onSequencePlaying);
  const witnessT = path?.witnesses.some(w => w.t === cursor.t && w.evidence) ? cursor.t : undefined;
  const atEnd = !!path && cursor.t === 1;
  const sceneReceipt = useMemo(() => review && path ? {...review, evidence: witnessT === undefined ? undefined :
    pathEvidence(path, witnessT)} : review, [review, path, witnessT, atEnd]);
  const sceneReady = useCallback((_: VisualizationReceipt, issue?: string) => {
    if (review) onReviewReady?.(review, error || issue);
    if (path && review) onPathEndDrawn?.((atEnd || error || issue) ? review : null);
  }, [review, onReviewReady, path, atEnd, onPathEndDrawn, error]);
  useEffect(() => { if (review && error) onReviewReady?.(review, error); }, [review, error, onReviewReady]);
  const relation = sweep && relationAt(sweep, angle);
  const pairColors = useMemo(() => {
    const byMember = new Map<string, Relation>();
    for (const pair of sweep?.pairs ?? []) {
      if (!completeMembers([pair.moving, pair.obstacle]) || !Array.isArray(pair.overlap_intervals_deg) ||
          !Array.isArray(pair.contact_intervals_deg) || !Array.isArray(pair.unresolved_intervals_deg)) continue;
      const state = relationAt(pair, angle);
      for (const member of [pair.moving, pair.obstacle]) {
        const key = memberKey(member), current = byMember.get(key);
        if (!current || relationStyles[current].priority < relationStyles[state].priority) byMember.set(key, state);
      }
    }
    return byMember;
  }, [sweep, angle]);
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
  useLayoutEffect(() => { currentModel?.setSelection(selected, path); }, [currentModel, selected, path]);
  useLayoutEffect(() => { currentModel?.setPreview(deltas, error ? undefined : path, cursor.t); }, [currentModel, deltas, path, cursor.t, error]);
  const visualState = useMemo(() => ({ angle, shellValue, regionId, selected, deltas, t: cursor.t }),
    [angle, shellValue, regionId, selected, deltas, cursor.t]);
  useLayoutEffect(() => { currentModel?.selectRegion(regionId); }, [currentModel, regionId]);
  useLayoutEffect(() => { currentModel?.setTranslucent(shell.entity, shell.part); }, [currentModel, shell]);
  useLayoutEffect(() => {
    currentModel?.setAngle(angle, pairColors);
  }, [currentModel, angle, pairColors]);
  const complete = sweep && sweep.complete !== false && !sweep.unresolved_intervals_deg.length;
  return <>
    <div className="region-tools source-caption"><strong>{path ? "只读平移路径" : motion ? "共轴转动回放" : "源曲面"}</strong>
      <span>{branch} · 第 {step} 步{loading ? " · 更新中" : currentModel && " · " + currentModel.triangleCount.toLocaleString() + " 个三角面"}</span>
      {currentModel && currentModel.parts.size > 0 && <label>半透明外壳
        <select value={shellValue} onChange={e => chooseShell(e.currentTarget.value)}>
          <option value="">无</option>
          {Array.from(currentModel.parts, ([entity, parts]) => <optgroup key={entity} label={entity}>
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
      {model && <Scene cubes={staticCubes} inspected={null} onInspect={ignorePick} cellSize={cellSize}
        surface={model.root} surfaceAngle={visualState} regionBounds={currentModel && !sweep ? focus?.world_bounds_m : null}
        visualization={currentModel ? sceneReceipt : null} onReviewReady={sceneReady}
        onPickSurface={currentModel && !loading && !sweep && !path ? onPick : undefined}/>}
      {!model && <p className="scene-error" role="status">{error || (empty ? "这一步没有实体。" : "正在读取历史源曲面…")}</p>}
      {focus && currentModel && !sweep && !loading && <div className="picked region-card" aria-live="polite"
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
    {path && currentModel && !error && <section aria-label="平移路径回放" className="rotation-panel">
      <div className="rotation-slider"><label htmlFor="translation-progress">路径进度</label>
        <input id="translation-progress" type="range" min="0" max="1" step="any" value={cursor.t}
          onChange={event => cursor.inspect(event.currentTarget.valueAsNumber)}/>
        <output>{Math.round(cursor.t * 100)}%</output>
        <button type="button" onClick={cursor.toggle}>{cursor.playing ? "暂停路径" : cursor.t === 1 ? "重播路径" : "播放路径"}</button></div>
      <small>移动侧 {path.moving.part_id ?? path.moving.entity_id} · 固定侧 {path.fixed.part_id ?? path.fixed.entity_id}
        {" · 世界偏移 (" + pathOffset(path, cursor.t).map(n => Number(n.toPrecision(4))).join(", ") + ") m"}</small>
      {path.witnesses.length > 0 && <div>{path.witnesses.map(w =>
        <button type="button" key={w.label} aria-pressed={cursor.t === w.t} onClick={() => cursor.inspect(w.t)}>
          {w.label} · t={Number(w.t.toPrecision(6))}</button>)}</div>}
    </section>}
    {missingTarget && <p role="status">{error}</p>}
    {sweep && <section aria-label="转动查询回放" className="rotation-panel">
      <div className="rotation-slider"><label htmlFor="rotation-angle">转角</label>
        <input id="rotation-angle" type="range" min={sweep.angle_range_deg[0]} max={sweep.angle_range_deg[1]}
          step="any" value={angle} disabled={recordToken !== undefined} onChange={e => inspectAngle(e.currentTarget.valueAsNumber)}/>
        <output>{degrees(angle)}</output><strong data-relation={relation && relationStyles[relation].label}
          style={{color: relation ? '#' + relationStyles[relation].edge.toString(16).padStart(6, '0') : undefined}}>
          {relation && relationStyles[relation].label}</strong>
        <button type="button" disabled={recordToken !== undefined} onClick={playSweep}>{rotating ? "暂停扫掠" :
          sweep.first_contact_deg !== null ? "播放至首次接触" : "播放查询角域"}</button></div>
      <div>首次接触 {sweep.first_contact_deg === null ? (complete ? "无" : "未决") :
        <button type="button" disabled={recordToken !== undefined} onClick={() => inspectAngle(sweep.first_contact_deg!)}>{degrees(sweep.first_contact_deg)}</button>}
        <span>重叠区间 {sweep.overlap_intervals_deg.length ? sweep.overlap_intervals_deg.map((interval, index) =>
          <button type="button" key={index} title="查看区间中点的穿入姿态"
            disabled={recordToken !== undefined} onClick={() => inspectAngle((interval.start_deg + interval.end_deg)/2)}>{rangeText(interval)}</button>) : (complete ? "无" : "未决")}</span></div>
      {sweep.pairs?.filter(pair => completeMembers([pair.moving, pair.obstacle]) && Array.isArray(pair.overlap_intervals_deg) &&
        Array.isArray(pair.contact_intervals_deg) && Array.isArray(pair.unresolved_intervals_deg)).map(pair => {
        const state = relationAt(pair, angle);
        return <small key={memberKey(pair.moving) + memberKey(pair.obstacle)} data-motion-pair={state}>
          {pair.moving.entity_id}/{pair.moving.part_id} ↔ {pair.obstacle.entity_id}/{pair.obstacle.part_id} · {relationStyles[state].label}</small>;
      })}
      <small>{pairColors.size ? "红色框表示穿入，琥珀色框表示接触，紫色框表示未决。" : "此回执仅提供整组角区间。"}虚线为转轴。</small>
    </section>}
  </>;
}
