import { useEffect, useState } from "react";
import * as THREE from "three";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";
import { callTool } from "../../api/session";
import type { Cube, Vec3 } from "../../model/replay";
import { matrix, transpose } from "../../geometry/pose";
import type { VoxelPart, voxelizeSurfaces } from "../../geometry/surfaceVoxels";

export type SurfaceCut = ReturnType<typeof voxelizeSurfaces>;
export interface DisplaySnapshot { branch: string; step: number; cubes: Cube[] }
export interface DisplayFocus { key: string; point: Vec3 }
export function partKey(c: Cube) { return JSON.stringify([c.entityId, c.partId]); }

// Recover the stored root corner in the asset frame so adjacent displayed
// surface cells share the same lattice through translation and rotation.
function gridOrigin(cube: Cube): Vec3 {
  const out = [...cube.localCorner!] as Vec3;
  let width = cube.size!, morton = cube.cellAddress!.morton;
  for (let i = 0; i < cube.cellAddress!.depth; i++) {
    const octant = morton % 8;
    for (let j = 0; j < 3; j++) if (octant & (1 << j)) out[j] -= width;
    morton = Math.floor(morton / 8);
    width *= 2;
  }
  return out;
}

export async function loadParts(snapshot: DisplaySnapshot, target?: {entity: string; part: string}): Promise<VoxelPart[]> {
  const samples = new Map<string, Cube>();
  for (const c of snapshot.cubes) if (c.sourceReadable && c.cellAddress && !samples.has(partKey(c))) samples.set(partKey(c), c);
  if (!samples.size) return [];
  const entityIds = Array.from(new Set(Array.from(samples.values(), c => c.entityId!)));
  const { result } = await callTool<{content_base64: string}>("model-export-geometry", {
    branch: snapshot.branch, step: snapshot.step, entity_ids: entityIds, mode: "parts", surface: "source",
    ...(target && {entity_ids: [target.entity], part_ids: [target.part]}),
  }, {source_message: "读取当前快照的部件曲面，用于按格宽显示三维外壳",
    backgroundSync: true, activityKind: "visualization"}, 120000);
  const glb = await new GLTFLoader().parseAsync(Uint8Array.from(atob(result.content_base64), c => c.charCodeAt(0)).buffer, "");
  glb.scene.updateMatrixWorld(true);
  const parts: VoxelPart[] = [];
  glb.scene.traverse(node => {
    if (!(node instanceof THREE.Mesh)) return;
    const source = node.userData.angrid?.triangle_sources?.[0];
    const key = JSON.stringify([source?.entity_id, source?.part_id]);
    const c = samples.get(key);
    if (c?.worldPose) {
      const origin = gridOrigin(c);
      const position = node.geometry.getAttribute("position"), index = node.geometry.index;
      const count = index?.count ?? position.count;
      const triangles = new Float64Array(count * 3);
      const inverse = transpose(matrix(c.worldPose.axes)), shift = c.worldPose.translation;
      const point = new THREE.Vector3();
      for (let i = 0; i < count; i++) {
        point.fromBufferAttribute(position, index ? index.getX(i) : i).applyMatrix4(node.matrixWorld);
        const x = point.x - shift[0], y = -point.z - shift[1], z = point.y - shift[2];
        for (let a = 0; a < 3; a++) triangles[3*i+a] = inverse[a][0]*x + inverse[a][1]*y + inverse[a][2]*z;
      }
      const indexedOrder = source.triangle_fidelity === "recorded_part_triangles_in_order" &&
        source.first_source_face === 0 && source.triangle_count === count / 3;
      const provenance = source.cut_provenance;
      const parents = provenance?.parent?.source_face_ids;
      const capFaces = indexedOrder && provenance?.null_parent_face === "generated_planar_cap" &&
        Array.isArray(parents) && parents.length === count / 3
        ? parents.flatMap((id: unknown, i: number) => id === null ? [i] : []) : undefined;
      parts.push({key, triangles, origin, rootSize: c.size! * 2 ** c.cellAddress!.depth, indexedOrder, capFaces});
    }
    node.geometry.dispose();
    (Array.isArray(node.material) ? node.material : [node.material]).forEach(material => material.dispose());
  });
  if (parts.length !== samples.size) throw Error("导出的源曲面未覆盖全部请求部件");
  return parts;
}

export function useSurfaceCut(snapshot: DisplaySnapshot | undefined, width: number | null, depth?: number, focus?: DisplayFocus) {
  const [source, setSource] = useState<{snapshot: DisplaySnapshot; parts?: VoxelPart[]; error?: string}>();
  type CutRequest = {snapshot: DisplaySnapshot; width: number; depth?: number; focus?: DisplayFocus};
  const [cut, setCut] = useState<CutRequest & {result: SurfaceCut}>();
  const [failure, setFailure] = useState<CutRequest & {error: string}>();
  useEffect(() => {
    if (!snapshot) return;
    let active = true;
    loadParts(snapshot).then(parts => { if (active) setSource({snapshot, parts}); },
      error => { if (active) setSource({snapshot, error: String(error)}); });
    return () => { active = false; };
  }, [snapshot]);
  useEffect(() => {
    if (!snapshot || source?.snapshot !== snapshot || !source.parts?.length || width === null) return;
    const request = {snapshot, width, depth, focus};
    const sourceParts = source.parts;
    let active = true;
    let worker: Worker | undefined;
    // Coalesce intermediate stops before copying the source triangles to a worker.
    const timer = window.setTimeout(() => {
      worker = new Worker(new URL("./displaySurfaceWorker.ts", import.meta.url), {type: "module"});
      worker.onmessage = ({data}) => {
        if (active) {
          if (data.error) setFailure({...request, error: data.error});
          else { setCut({...request, result: data.result}); setFailure(undefined); }
        }
        worker?.terminate();
      };
      worker.onerror = e => {
        if (active) setFailure({...request, error: e.message});
        worker?.terminate();
      };
      const parts = focus ? sourceParts.map(part => part.key === focus.key ? {...part, focusPoint: focus.point} : part) : sourceParts;
      worker.postMessage({ parts, width, depth });
    }, 100);
    return () => { active = false; window.clearTimeout(timer); worker?.terminate(); };
  }, [snapshot, source, width, depth, focus]);
  const matches = (r?: CutRequest) => r && r.snapshot === snapshot && r.width === width && r.depth === depth && r.focus === focus;
  const error = matches(failure) ? failure?.error : source?.snapshot === snapshot ? source?.error : undefined;
  return {result: cut?.snapshot === snapshot ? cut?.result : undefined, pending: !matches(cut) && !error,
    error, sourceParts: source?.snapshot === snapshot ? source?.parts : undefined};
}
