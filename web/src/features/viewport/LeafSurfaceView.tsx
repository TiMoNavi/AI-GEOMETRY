import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import * as THREE from "three";
import Scene from "./Scene";
import { callTool } from "../../api/session";
import type { Cube, Vec3 } from "../../model/replay";

interface Leaf {
  entityId: string; partId: string; branch: string; step: number;
  depth: number; morton: number; faceId?: number; sessionId?: string;
}
interface Patch { dimension: number; face_id: number; vertices_m: Vec3[] }
interface Page {
  address: { lower_m: Vec3; upper_m: Vec3 };
  evidence: { patch_coverage: string }; candidate_count: number;
  patches: Patch[]; next_offset: number | null;
}
const noCubes: Cube[] = [];
const ignorePick = () => {};

function drawLeaf(bounds: Page["address"], patches: Patch[]) {
  const group = new THREE.Group();
  const low = bounds.lower_m;
  const width = bounds.upper_m[0] - low[0];
  // Render in a leaf-local frame. This preserves small patches far from the scene origin.
  const local = (p: Vec3) => p.map((v, i) => v - low[i]);
  const geometry = new THREE.BoxGeometry(width, width, width);
  const fill = new THREE.MeshBasicMaterial({color: 0x8fb0be, transparent: true, opacity: .075,
    depthWrite: false, side: THREE.FrontSide});
  const box = new THREE.Mesh(geometry, fill);
  box.position.setScalar(width / 2);
  const edges = new THREE.EdgesGeometry(geometry);
  const edgeMaterial = new THREE.LineBasicMaterial({color: 0x586f82});
  box.add(new THREE.LineSegments(edges, edgeMaterial));
  group.add(box);
  const triangles: number[] = [], segments: number[] = [], points: number[] = [];
  for (const patch of patches) {
    const vertices = patch.vertices_m.map(local);
    if (patch.dimension === 2) {
      // A plane triangle clipped to a cube is convex, including when it has more than three corners.
      for (let j = 2; j < vertices.length; j++) triangles.push(...vertices[0], ...vertices[j - 1], ...vertices[j]);
    } else if (patch.dimension === 1 && vertices.length >= 2) {
      segments.push(...vertices[0], ...vertices[vertices.length - 1]);
    } else if (vertices.length) points.push(...vertices[0]);
  }
  function buffer(coords: number[]) {
    return new THREE.BufferGeometry().setAttribute("position", new THREE.Float32BufferAttribute(coords, 3));
  }
  const surface = buffer(triangles);
  surface.computeVertexNormals();
  const material = new THREE.MeshStandardMaterial({color: 0x359982, side: THREE.DoubleSide, roughness: .8});
  const line = buffer(segments), dots = buffer(points);
  const lineMaterial = new THREE.LineBasicMaterial({color: 0x9b4c14});
  const dotMaterial = new THREE.PointsMaterial({color: 0xa34712, size: 4, sizeAttenuation: false});
  group.add(new THREE.Mesh(surface, material), new THREE.LineSegments(line, lineMaterial), new THREE.Points(dots, dotMaterial));
  return { group, width, release() {
    for (const resource of [geometry, fill, edges, edgeMaterial, surface, material, line, dots, lineMaterial, dotMaterial])
      resource.dispose();
  }};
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
      const patches: Patch[] = [];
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
    <div className="leaf-view-scene">{model && <Scene cubes={noCubes} inspected={null} onInspect={ignorePick}
      cellSize={model.width} surface={model.group}/>}</div>
    <output role={error ? "alert" : "status"}>{error || status}</output>
  </dialog>, document.body);
}

export function LeafSurfaceButton(leaf: Leaf) {
  const [open, setOpen] = useState(false);
  return <><button className="leaf-view-trigger" type="button" onClick={() => setOpen(true)}>查看格内曲面</button>
    {open && <LeafDialog key={JSON.stringify(leaf)} leaf={leaf} close={() => setOpen(false)}/>}</>;
}
