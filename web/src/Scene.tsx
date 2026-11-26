import { useEffect, useRef, useState } from "react";
import { Focus, ZoomIn, ZoomOut } from "lucide-react";
import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import type { Cube, Vec3 } from "./replay";

interface SceneProps {
  cubes: Cube[];
  cellSize: number;
  inspected: string | null;
  onInspect: (id: string | null) => void;
  ghosts?: Vec3[];
}

interface SceneView {
  update: (cubes: Cube[], cellSize: number, inspected: string | null, ghosts?: Vec3[]) => void;
  zoom: (factor: number) => void;
  reset: () => void;
}

export default function Scene({ cubes, cellSize, inspected, onInspect, ghosts }: SceneProps) {
  const surfaceRef = useRef<HTMLDivElement>(null);
  const viewRef = useRef<SceneView | null>(null);
  const inspectRef = useRef(onInspect);
  const [unavailable, setUnavailable] = useState(false);

  useEffect(() => { inspectRef.current = onInspect; }, [onInspect]);

  useEffect(() => {
    const surface = surfaceRef.current;
    if (!surface) return;

    let renderer: THREE.WebGLRenderer;
    try {
      renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
    } catch {
      setUnavailable(true);
      return;
    }
    const canvas = renderer.domElement;
    canvas.setAttribute("role", "img");
    canvas.setAttribute("aria-label", "三维方块场景，Z 轴向上");
    canvas.style.display = "block";
    canvas.style.touchAction = "none";
    surface.appendChild(canvas);
    renderer.setClearColor(0xffffff, 0);
    renderer.shadowMap.enabled = true;
    renderer.shadowMap.type = THREE.PCFSoftShadowMap;

    const scene = new THREE.Scene();
    const camera = new THREE.OrthographicCamera(-1, 1, 1, -1, 0.01, 90);
    camera.up.set(0, 0, 1);
    const controls = new OrbitControls(camera, canvas);
    controls.maxPolarAngle = Math.PI / 2 - 0.04;
    controls.minZoom = 0.4;
    controls.maxZoom = 6;
    controls.screenSpacePanning = true;

    const fill = new THREE.HemisphereLight(0xffffff, 0xd8e4e7, 1.9);
    fill.position.set(0, 0, 3);
    const sun = new THREE.DirectionalLight(0xffffff, 2.25);
    sun.position.set(-2.8, -2.1, 5.4);
    sun.castShadow = true;
    sun.shadow.mapSize.set(1024, 1024);
    Object.assign(sun.shadow.camera, { left: -2.2, right: 2.2, top: 2.2, bottom: -2.2, near: 0.1, far: 18 });
    sun.shadow.camera.updateProjectionMatrix();
    sun.shadow.normalBias = 0.003;
    sun.shadow.bias = -0.0002;
    scene.add(fill, sun);

    const grid = new THREE.GridHelper(24, 96, 0x8ca5a1, 0x9dafac);
    grid.rotation.x = Math.PI / 2;
    grid.material.transparent = true;
    grid.material.opacity = 0.3;
    grid.material.depthWrite = false;
    grid.position.z = -0.002;
    scene.add(grid);
    const floorGeometry = new THREE.PlaneGeometry(24, 24);
    const floorMaterial = new THREE.ShadowMaterial({ opacity: 0.13, depthWrite: false });
    const floor = new THREE.Mesh(floorGeometry, floorMaterial);
    floor.receiveShadow = true;
    floor.position.z = -0.0025;
    scene.add(floor);

    const geometry = new THREE.BoxGeometry(1, 1, 1);
    const edges = new THREE.EdgesGeometry(geometry);
    const neutral = new THREE.MeshLambertMaterial({ color: 0xafbfbe });
    const selected = new THREE.MeshLambertMaterial({ color: 0x59ccaa });
    const edge = new THREE.LineBasicMaterial({ color: 0x668380 });
    const selectedEdge = new THREE.LineBasicMaterial({ color: 0x328b73 });
    const inspectedEdge = new THREE.LineBasicMaterial({ color: 0x164c44 });
    const ghostMaterial = new THREE.LineDashedMaterial({
      color: 0x629487, dashSize: 0.10, gapSize: 0.09, transparent: true, opacity: 0.6, depthWrite: false,
    });
    const objects = new Map<string, THREE.Mesh<THREE.BoxGeometry, THREE.MeshLambertMaterial>>();
    const outlines = new THREE.Group();
    scene.add(outlines);
    let cell = 0.25;
    let drawHandle = 0;
    const draw = () => {
      if (drawHandle) return;
      drawHandle = requestAnimationFrame(() => {
        drawHandle = 0;
        renderer.render(scene, camera);
      });
    };
    const reset = () => {
      controls.target.set(1.5 * cell, 1.5 * cell, 2.25 * cell);
      camera.position.set(7.8 * cell, -8.8 * cell, 7.9 * cell).add(controls.target);
      camera.zoom = 1;
      camera.updateProjectionMatrix();
      controls.update();
      draw();
    };
    const resize = () => {
      const { width, height } = surface.getBoundingClientRect();
      if (height <= 0 || width <= 0) return;
      const aspect = width / height;
      const halfHeight = Math.max(3.9, 3.5 / aspect) * cell;
      camera.left = -halfHeight * aspect;
      camera.right = halfHeight * aspect;
      camera.top = halfHeight;
      camera.bottom = -halfHeight;
      camera.updateProjectionMatrix();
      renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
      renderer.setSize(width, height);
      draw();
    };
    const zoom = (factor: number) => {
      camera.zoom = THREE.MathUtils.clamp(camera.zoom * factor, controls.minZoom, controls.maxZoom);
      camera.updateProjectionMatrix();
      controls.update();
      draw();
    };
    controls.addEventListener("change", draw);
    reset();
    resize();
    const observer = new ResizeObserver(resize);
    observer.observe(surface);

    const ray = new THREE.Raycaster();
    const pointer = new THREE.Vector2();
    function pick(event: PointerEvent) {
      const bounds = canvas.getBoundingClientRect();
      pointer.set((event.clientX - bounds.left) / bounds.width * 2 - 1,
                  -(event.clientY - bounds.top) / bounds.height * 2 + 1);
      camera.updateMatrixWorld();
      scene.updateMatrixWorld(true);
      ray.setFromCamera(pointer, camera);
      const [hit] = ray.intersectObjects(Array.from(objects.values()), false);
      return hit ? hit.object.name : null;
    }
    let tap: { id: number; x: number; y: number } | null = null;
    const down = (event: PointerEvent) => {
      tap = event.button === 0 && event.isPrimary ? { id: event.pointerId, x: event.clientX, y: event.clientY } : null;
    };
    const move = (event: PointerEvent) => {
      if (tap && Math.hypot(event.clientX - tap.x, event.clientY - tap.y) > 5) tap = null;
      if (!event.buttons && event.pointerType === "mouse") {
        canvas.style.cursor = pick(event) ? "pointer" : "grab";
      }
    };
    const up = (event: PointerEvent) => {
      if (tap?.id === event.pointerId && Math.hypot(event.clientX - tap.x, event.clientY - tap.y) <= 5) {
        inspectRef.current(pick(event));
      }
      tap = null;
    };
    const cancel = () => { tap = null; };
    canvas.addEventListener("pointerdown", down);
    canvas.addEventListener("pointermove", move);
    canvas.addEventListener("pointerup", up);
    canvas.addEventListener("pointercancel", cancel);

    viewRef.current = {
      reset, zoom,
      update(items, size, inspectedId, ghostCorners = []) {
        if (size !== cell) {
          cell = size;
          grid.scale.setScalar(cell / 0.25);
          resize();
          reset();
        }
        const visible = new Set(items.map(cube => cube.id));
        for (const [id, mesh] of objects) {
          if (!visible.has(id)) {
            scene.remove(mesh);
            objects.delete(id);
          }
        }
        for (const cube of items) {
          let mesh = objects.get(cube.id);
          if (!mesh) {
            mesh = new THREE.Mesh(geometry, neutral);
            mesh.name = cube.id;
            mesh.castShadow = mesh.receiveShadow = true;
            mesh.add(new THREE.LineSegments(edges, edge));
            scene.add(mesh);
            objects.set(cube.id, mesh);
          }
          mesh.position.fromArray(cube.corner).addScalar(size / 2);
          mesh.scale.setScalar(size);
          mesh.material = cube.selected ? selected : neutral;
          const outline = mesh.children[0] as THREE.LineSegments<THREE.EdgesGeometry, THREE.LineBasicMaterial>;
          outline.material = cube.id === inspectedId ? inspectedEdge : cube.selected ? selectedEdge : edge;
        }
        while (outlines.children.length > ghostCorners.length) {
          outlines.remove(outlines.children[outlines.children.length - 1]);
        }
        ghostCorners.forEach((corner, index) => {
          const ghost = outlines.children[index] ?? new THREE.LineSegments(edges, ghostMaterial).computeLineDistances();
          if (!ghost.parent) outlines.add(ghost);
          ghost.position.fromArray(corner).addScalar(size / 2);
          ghost.scale.setScalar(size);
        });
        draw();
      },
    };
    return () => {
      viewRef.current = null;
      observer.disconnect();
      controls.removeEventListener("change", draw);
      controls.dispose();
      canvas.removeEventListener("pointerdown", down);
      canvas.removeEventListener("pointermove", move);
      canvas.removeEventListener("pointerup", up);
      canvas.removeEventListener("pointercancel", cancel);
      cancelAnimationFrame(drawHandle);
      for (const resource of [geometry, edges, floorGeometry, floorMaterial, neutral, selected, edge,
                              selectedEdge, inspectedEdge, ghostMaterial, grid.geometry, grid.material]) {
        resource.dispose();
      }
      sun.shadow.dispose();
      renderer.dispose();
      canvas.remove();
    };
  }, []);

  useEffect(() => {
    viewRef.current?.update(cubes, cellSize, inspected, ghosts);
  }, [cubes, cellSize, inspected, ghosts]);

  return <div className="viewport-scene">
    <div className="scene-surface" ref={surfaceRef} style={{ position: "absolute", inset: 0 }} />
    {unavailable && <p className="scene-error" role="status">三维视图需要浏览器支持 WebGL 2。</p>}
    <div className="scene-tools" role="toolbar" aria-label="场景视角">
      <button type="button" title="放大" aria-label="放大" disabled={unavailable}
        onClick={() => viewRef.current?.zoom(1.25)}><ZoomIn size={17} /></button>
      <button type="button" title="缩小" aria-label="缩小" disabled={unavailable}
        onClick={() => viewRef.current?.zoom(0.8)}><ZoomOut size={17} /></button>
      <button type="button" title="复位视角" aria-label="复位视角" disabled={unavailable}
        onClick={() => viewRef.current?.reset()}><Focus size={17} /></button>
    </div>
  </div>;
}
