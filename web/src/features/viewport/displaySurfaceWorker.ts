import { voxelizeSurfaces, type VoxelPart } from "../../geometry/surfaceVoxels";

self.onmessage = (event: MessageEvent<{ parts: VoxelPart[]; width: number; depth?: number }>) => {
  try {
    const result = voxelizeSurfaces(event.data.parts, event.data.width, event.data.depth);
    self.postMessage({ result }, { transfer: result.parts.map(p => p.boxes.buffer as ArrayBuffer) });
  } catch (error) {
    self.postMessage({ error: error instanceof Error ? error.message : String(error) });
  }
};
