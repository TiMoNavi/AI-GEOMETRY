import * as THREE from "three";
import type { SurfaceCut } from "./displaySurface";
import { matrix } from "../../geometry/pose.ts";
import type { Cube } from "../../model/replay";
import type { VoxelPart } from "../../geometry/surfaceVoxels";

export function surfaceCutMeshes(cut: SurfaceCut, samples: Map<string, Cube>, surfaces?: VoxelPart[]) {
  const root = new THREE.Group();
  const mixed = Boolean(surfaces);
  const material = new THREE.MeshLambertMaterial({ transparent: mixed, opacity: mixed ? .07 : 1,
    depthWrite: !mixed });
  material.onBeforeCompile = shader => {
    shader.vertexShader = "attribute vec3 cellCounts; varying vec2 cellUV;\n" + shader.vertexShader.replace(
      "#include <uv_vertex>", `#include <uv_vertex>
      vec3 lattice = (position + 0.5) * cellCounts;
      cellUV = abs(normal.x) > 0.5 ? lattice.yz : (abs(normal.y) > 0.5 ? lattice.xz : lattice.xy);`);
    shader.fragmentShader = "varying vec2 cellUV;\n" + shader.fragmentShader.replace("#include <color_fragment>",
      `#include <color_fragment>
       vec2 perPixel = max(fwidth(cellUV), vec2(0.00001));
       vec2 dist = abs(fract(cellUV - 0.5) - 0.5) / perPixel;
       vec2 opacity = (1.0 - smoothstep(vec2(0.05), vec2(0.75), dist))
                    * (1.0 - smoothstep(vec2(0.12), vec2(0.4), perPixel));
       float gridLine = max(opacity.x, opacity.y);
       diffuseColor.rgb *= 1.0 - 0.40 * gridLine;
       ${mixed ? "diffuseColor.a = mix(0.05, 0.29, gridLine);" : ""}`);
  };
  material.customProgramCacheKey = () => mixed ? "mixed-cell-shell" : "opaque-cell-shell";
  const depth = mixed ? new THREE.MeshBasicMaterial({ colorWrite: false, side: THREE.DoubleSide }) : null;
  const cellDepth = mixed ? new THREE.MeshBasicMaterial({ transparent: true, colorWrite: false,
    depthWrite: true, blending: THREE.NoBlending }) : null;
  const skin = mixed ? new THREE.MeshLambertMaterial({color: 0x76aaa1, transparent: true, opacity: .69,
    side: THREE.DoubleSide, depthWrite: false, forceSinglePass: true}) : null;
  const sources = new Map(surfaces?.map(p => [p.key, p]));
  let triangleCount = 0, boxCount = 0;
  const transform = new THREE.Matrix4();
  for (const part of cut.parts) {
    const sample = samples.get(part.key);
    const count = part.boxes.length / 6;
    if (!count || !sample) continue;
    const geometry = new THREE.BoxGeometry(1, 1, 1);
    const counts = new Float32Array(3 * count);
    const blocks = new THREE.InstancedMesh(geometry, material, count);
    boxCount += count;
    const color = new THREE.Color(sample.selected ? 0x59ccaa : 0xafbfbe);
    const b = part.boxes;
    for (let i = 0; i < count; i++) {
      const j = 6 * i, sx = b[j+3], sy = b[j+4], sz = b[j+5];
      transform.makeScale(sx, sy, sz).setPosition(b[j] + sx/2, b[j+1] + sy/2, b[j+2] + sz/2);
      blocks.setMatrixAt(i, transform);
      blocks.setColorAt(i, color);
      const width = part.detail && i >= part.detail.firstBox ? part.detail.width : part.width;
      counts.set([Math.round(sx / width), Math.round(sy / width), Math.round(sz / width)], 3*i);
    }
    geometry.setAttribute("cellCounts", new THREE.InstancedBufferAttribute(counts, 3));
    blocks.userData.partKey = part.key;
    blocks.userData.cellWidth = part.width;
    blocks.userData.detail = part.detail;
    blocks.userData.boxes = b;
    blocks.userData.cellCount = part.cellCount;
    const pose = sample.worldPose;
    if (pose) {
      const [a,b,c] = matrix(pose.axes);
      transform.set(...a, 0, ...b, 0, ...c, 0, 0, 0, 0, 1);
      blocks.quaternion.setFromRotationMatrix(transform);
      blocks.position.fromArray(pose.translation);
    }
    root.add(blocks);
    const src = sources.get(part.key);
    if (src && depth && skin && cellDepth) {
      const geom = new THREE.BufferGeometry();
      geom.setAttribute("position", new THREE.Float32BufferAttribute(src.triangles, 3));
      geom.computeVertexNormals();
      const occluder = new THREE.Mesh(geom, depth);
      occluder.position.copy(blocks.position);
      occluder.quaternion.copy(blocks.quaternion);
      occluder.renderOrder = -10;
      root.add(occluder);
      const shade = new THREE.Mesh(geom, skin);
      shade.position.copy(blocks.position);
      shade.quaternion.copy(blocks.quaternion);
      // Depth from the nearest actual source triangle rejects back surfaces
      // and hidden voxel layers. The visible grid is composited over that skin.
      shade.renderOrder = 1;
      // Keep only the nearest voxel face in front of the already shaded source.
      // The transparent queue ensures all skins are drawn before any cell depth.
      const shellDepth = new THREE.InstancedMesh(geometry, cellDepth, count);
      shellDepth.instanceMatrix = blocks.instanceMatrix;
      shellDepth.position.copy(blocks.position);
      shellDepth.quaternion.copy(blocks.quaternion);
      shellDepth.renderOrder = 2;
      root.add(shellDepth);
      blocks.renderOrder = 3;
      root.add(shade);
      triangleCount += src.triangles.length / 9;
    }
  }
  root.updateMatrixWorld(true);
  return {root, boxCount, triangleCount, setSkinOpacity(opacity: number) {
    if (skin) skin.opacity = opacity;
  }, release() {
    const geometries = new Set<THREE.BufferGeometry>();
    root.children.forEach(child => {
      if (child instanceof THREE.Mesh) geometries.add(child.geometry);
      if (child instanceof THREE.InstancedMesh) child.dispose();
    });
    geometries.forEach(g => g.dispose());
    material.dispose();
    depth?.dispose();
    cellDepth?.dispose();
    skin?.dispose();
  }};
}

// Intersect the same disjoint occupied blocks that WebGL draws, in part-local coordinates.
// The unit-box slab test also works for compressed strips with unequal dimensions.
export function pickSurfaceCut(group: THREE.Group, ray: THREE.Ray, near: number, far: number) {
  let distance = far;
  let key: string | undefined;
  const local = new THREE.Ray(), inverse = new THREE.Matrix4();
  for (const mesh of group.children) {
    const boxes: Float32Array = mesh.userData.boxes;
    if (!boxes) continue;
    local.copy(ray).applyMatrix4(inverse.copy(mesh.matrixWorld).invert());
    const origin = local.origin.toArray(), direction = local.direction.toArray();
    for (let i = 0; i < boxes.length; i += 6) {
      let start = near, end = distance;
      for (let axis = 0; axis < 3; axis++) {
        const low = boxes[i + axis], high = low + boxes[i + 3 + axis];
        if (direction[axis] === 0) {
          if (origin[axis] < low || origin[axis] > high) { end = -Infinity; break; }
        } else {
          const a = (low - origin[axis]) / direction[axis], b = (high - origin[axis]) / direction[axis];
          start = Math.max(start, Math.min(a, b));
          end = Math.min(end, Math.max(a, b));
          if (start > end) break;
        }
      }
      if (start <= end && (start < distance || !key)) { distance = start; key = mesh.userData.partKey; }
    }
  }
  return key ? {key, distance} : null;
}
