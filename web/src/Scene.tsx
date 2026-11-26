import { useEffect, useRef, useState } from "react";
import { Focus, ZoomIn, ZoomOut } from "lucide-react";
import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import type { Cube, Ghost, Vec3 } from "./replay";
import type { Bounds } from "./regionPicking";
import { maxProxyLevel } from "./lod";
import { buildDisplayTree, pickDisplayLeaf, visibleProxies } from "./visibleLod";

const lodThresholds = [12, 160, 16, 4];
const lodLabels = ["自动", "粗", "标准", "细"];

interface SceneProps {
  cubes: Cube[];
  cellSize: number;
  inspected: string | null;
  onInspect: (id: string | null) => void;
  onPickRegion?: (cube: Cube) => void;
  hoverRegion?: (cube: Cube) => Bounds | null;
  regionBounds?: Bounds | null;
  ghosts?: Ghost[];
}

interface SceneView {
  update: (cubes: Cube[], cellSize: number, inspected: string | null, ghosts?: Ghost[], quality?: number) => void;
  zoom: (factor: number) => void;
  reset: () => void;
  showRegion: (bounds: Bounds | null) => void;
}

export default function Scene({ cubes, cellSize, inspected, onInspect, ghosts, onPickRegion, hoverRegion, regionBounds }: SceneProps) {
  const surfaceRef = useRef<HTMLDivElement>(null);
  const viewRef = useRef<SceneView | null>(null);
  const callbacks = useRef({ onInspect, onPickRegion, hoverRegion });
  const [unavailable, setUnavailable] = useState(false);
  const [quality, setQuality] = useState(0);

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
    controls.minZoom = 0.05;
    controls.maxZoom = 16;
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
    const hoverEdge = new THREE.LineBasicMaterial({ color: 0x925805, depthTest: false, depthWrite: false });
    const focusEdge = new THREE.LineBasicMaterial({ color: 0x1840a6, depthTest: false, depthWrite: false });
    const hoverOutline = new THREE.LineSegments(edges, hoverEdge);
    const focusOutline = new THREE.LineSegments(edges, focusEdge);
    hoverOutline.renderOrder = 2;
    focusOutline.renderOrder = 3;
    hoverOutline.visible = focusOutline.visible = false;
    scene.add(hoverOutline, focusOutline);
    const voxelMaterial = new THREE.MeshLambertMaterial();
    voxelMaterial.onBeforeCompile = shader => {
      shader.vertexShader = "varying vec2 faceUV;\n" + shader.vertexShader.replace("#include <uv_vertex>",
        "#include <uv_vertex>\n faceUV = uv;");
      shader.fragmentShader = "varying vec2 faceUV;\n" + shader.fragmentShader.replace("#include <color_fragment>",
        `#include <color_fragment>
        vec2 toEdge = min(faceUV, 1.0 - faceUV) / max(fwidth(faceUV), vec2(0.00001));
        diffuseColor.rgb *= mix(0.52, 1.0, smoothstep(0.05, 0.85, min(toEdge.x, toEdge.y)));`);
    };
    let voxelMesh: THREE.InstancedMesh | null = null;
    const instance = new THREE.Object3D();
    const highlightColor = new THREE.Color(0x197c68);
    const ghostMaterial = new THREE.LineDashedMaterial({
      color: 0x629487, dashSize: 0.10, gapSize: 0.09, transparent: true, opacity: 0.6, depthWrite: false,
    });
    const objects = new Map<string, THREE.Mesh<THREE.BoxGeometry, THREE.MeshLambertMaterial>>();
    const leaves = new Map<string, Cube>();
    let hovered: Cube | null = null;
    const outlines = new THREE.LineSegments(new THREE.BufferGeometry(), ghostMaterial);
    scene.add(outlines);
    let cell = 0.25;
    let currentCubes: Cube[] = [];
    let tree = buildDisplayTree(currentCubes, cell);
    const frustum = new THREE.Frustum();
    const projectionView = new THREE.Matrix4();
    const bounds = new THREE.Box3();
    const intersects = (corner: Vec3, size: number) => {
      bounds.min.fromArray(corner);
      bounds.max.copy(bounds.min).addScalar(size);
      return frustum.intersectsBox(bounds);
    };
    let currentInspected: string | null = null;
    let currentGhosts: Ghost[] = [];
    let framedModels = "";
    let fitRadius = 0;
    let qualityThreshold = lodThresholds[0];
    let drawHandle = 0;
    const draw = () => {
      if (drawHandle) return;
      drawHandle = requestAnimationFrame(() => {
        drawHandle = 0;
        renderer.render(scene, camera);
      });
    };
    function setOutline(line: typeof focusOutline, box?: Bounds | null) {
      line.visible = Boolean(box);
      if (box) {
        line.scale.set(box.max[0] - box.min[0], box.max[1] - box.min[1], box.max[2] - box.min[2]);
        line.position.fromArray(box.min).addScaledVector(line.scale, 0.5);
      }
    }
    function updateHover(cube: Cube | null) {
      hovered = cube;
      setOutline(hoverOutline, cube && callbacks.current.hoverRegion?.(cube));
      draw();
    }
    const updateDisplay = () => {
      const { height } = surface.getBoundingClientRect();
      if (height <= 0) return;
      const cellPixels = cell * camera.zoom / (camera.top - camera.bottom) * height;
      const level = maxProxyLevel(cellPixels, qualityThreshold);
      camera.updateMatrixWorld();
      frustum.setFromProjectionMatrix(projectionView.multiplyMatrices(camera.projectionMatrix, camera.matrixWorldInverse));
      const proxies = visibleProxies(tree, size =>
        maxProxyLevel(cellPixels * size / cell, qualityThreshold), intersects);
      canvas.dataset.displayProxyCount = String(proxies.length);
      canvas.dataset.modelProxyCount = String(proxies.filter(proxy => proxy.model).length);
      canvas.dataset.displayLevel = String(level);
      canvas.dataset.screenCellPixels = String(cellPixels);
      // Imported parts share one draw call even when thousands of surface cells are visible.
      const displayedVoxels = proxies.filter(p => p.model);
      if (displayedVoxels.length && (!voxelMesh || voxelMesh.instanceMatrix.count < displayedVoxels.length)) {
        if (voxelMesh) { scene.remove(voxelMesh); voxelMesh.dispose(); }
        voxelMesh = new THREE.InstancedMesh(geometry, voxelMaterial, 2 ** Math.ceil(Math.log2(displayedVoxels.length)));
        voxelMesh.castShadow = voxelMesh.receiveShadow = true;
        voxelMesh.frustumCulled = false;
        scene.add(voxelMesh);
      }
      if (voxelMesh) {
        voxelMesh.count = displayedVoxels.length;
        displayedVoxels.forEach((proxy, index) => {
          instance.position.fromArray(proxy.corner).addScalar(proxy.size / 2);
          instance.scale.setScalar(proxy.size);
          instance.updateMatrix();
          voxelMesh!.setMatrixAt(index, instance.matrix);
          voxelMesh!.setColorAt(index, proxy.ids.includes(currentInspected ?? "") ? highlightColor :
            proxy.selected ? selected.color : neutral.color);
        });
        voxelMesh.instanceMatrix.needsUpdate = true;
        if (voxelMesh.instanceColor) voxelMesh.instanceColor.needsUpdate = true;
        voxelMesh.boundingSphere = null;
      }
      const legacy = proxies.filter(p => !p.model);
      const visible = new Set(legacy.map(proxy => proxy.key));
      for (const [key, mesh] of objects) {
        if (visible.has(key)) continue;
        scene.remove(mesh);
        objects.delete(key);
      }
      for (const proxy of legacy) {
        let mesh = objects.get(proxy.key);
        if (!mesh) {
          mesh = new THREE.Mesh(geometry, neutral);
          mesh.name = proxy.key;
          mesh.castShadow = mesh.receiveShadow = true;
          mesh.add(new THREE.LineSegments(edges, edge));
          scene.add(mesh);
          objects.set(proxy.key, mesh);
        }
        mesh.position.fromArray(proxy.corner).addScalar(proxy.size / 2);
        mesh.scale.setScalar(proxy.size);
        mesh.material = proxy.selected ? selected : neutral;
        const outline = mesh.children[0] as THREE.LineSegments<THREE.EdgesGeometry, THREE.LineBasicMaterial>;
        outline.material = proxy.ids.includes(currentInspected ?? "") ? inspectedEdge :
          proxy.selected ? selectedEdge : edge;
      }
      draw();
    };
    const reset = () => {
      fitRadius = 0;
      if (framedModels) {
        const box = new THREE.Box3();
        const point = new THREE.Vector3();
        for (const cube of currentCubes) {
          point.fromArray(cube.corner);
          box.expandByPoint(point);
          box.expandByPoint(point.addScalar(cube.size ?? cell));
        }
        const sphere = box.getBoundingSphere(new THREE.Sphere());
        controls.target.copy(sphere.center);
        fitRadius = Math.max(cell, sphere.radius);
      } else controls.target.set(1.5 * cell, 1.5 * cell, 2.25 * cell);
      camera.position.set(7.8, -8.8, 7.9).multiplyScalar(Math.max(cell, fitRadius / 4)).add(controls.target);
      camera.far = Math.max(90, fitRadius * 12);
      camera.zoom = 1;
      controls.update();
      resize();
    };
    const resize = () => {
      const { width, height } = surface.getBoundingClientRect();
      if (height <= 0 || width <= 0) return;
      const aspect = width / height;
      const halfHeight = fitRadius ? fitRadius * 1.05 * Math.max(1, 1 / aspect) : Math.max(3.9, 3.5 / aspect) * cell;
      camera.left = -halfHeight * aspect;
      camera.right = halfHeight * aspect;
      camera.top = halfHeight;
      camera.bottom = -halfHeight;
      camera.updateProjectionMatrix();
      renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
      renderer.setSize(width, height);
      updateDisplay();
      draw();
    };
    const zoom = (factor: number) => {
      camera.zoom = THREE.MathUtils.clamp(camera.zoom * factor, controls.minZoom, controls.maxZoom);
      camera.updateProjectionMatrix();
      controls.update();
      updateDisplay();
    };
    const cameraChanged = () => {
      updateHover(null);
      updateDisplay();
    };
    controls.addEventListener("change", cameraChanged);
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
      ray.setFromCamera(pointer, camera);
      const id = pickDisplayLeaf(tree, ray.ray.origin.toArray() as Vec3, ray.ray.direction.toArray() as Vec3,
        camera.near, camera.far);
      return id === null ? null : leaves.get(id) ?? null;
    }
    let tap: { id: number; x: number; y: number } | null = null;
    const down = (event: PointerEvent) => {
      tap = event.button === 0 && event.isPrimary ? { id: event.pointerId, x: event.clientX, y: event.clientY } : null;
      updateHover(null);
    };
    const move = (event: PointerEvent) => {
      if (tap && Math.hypot(event.clientX - tap.x, event.clientY - tap.y) > 5) tap = null;
      if (!event.buttons && event.pointerType === "mouse") {
        const cube = pick(event);
        canvas.style.cursor = cube ? "pointer" : "grab";
        updateHover(cube);
      }
    };
    const up = (event: PointerEvent) => {
      if (tap?.id === event.pointerId && Math.hypot(event.clientX - tap.x, event.clientY - tap.y) <= 5) {
        const cube = pick(event);
        callbacks.current.onInspect(cube?.id ?? null);
        if (cube) callbacks.current.onPickRegion?.(cube);
      }
      tap = null;
    };
    const cancel = () => { tap = null; };
    const leave = () => updateHover(null);
    canvas.addEventListener("pointerdown", down);
    canvas.addEventListener("pointermove", move);
    canvas.addEventListener("pointerup", up);
    canvas.addEventListener("pointercancel", cancel);
    canvas.addEventListener("pointerleave", leave);

    viewRef.current = {
      reset, zoom,
      showRegion(box) {
        setOutline(focusOutline, box);
        updateHover(hovered);
      },
      update(items, size, inspectedId, ghostCorners = [], detail = 0) {
        let shouldReset = size !== cell;
        if (items !== currentCubes || size !== cell) {
          tree = buildDisplayTree(items, size);
          leaves.clear();
          for (const cube of items) {
            leaves.set(cube.id, cube);
          }
          updateHover(null);
          currentCubes = items;
          const ids = Array.from(new Set(items.filter(c => c.partId !== undefined).map(c => c.entityId))).sort();
          const group = ids.length ? JSON.stringify(ids) : "";
          shouldReset ||= framedModels !== group;
          framedModels = group;
        }
        if (size !== cell) {
          cell = size;
          grid.scale.setScalar(cell / 0.25);
        }
        currentInspected = callbacks.current.onPickRegion ? null : inspectedId;
        if (currentGhosts !== ghostCorners) {
          currentGhosts = ghostCorners;
          const edgeVertices = edges.getAttribute("position");
          const points = new Float32Array(ghostCorners.length * edgeVertices.count * 3);
          let i = 0;
          for (const { corner, size } of ghostCorners) {
            for (let j = 0; j < edgeVertices.count; j++) {
              points[i++] = corner[0] + size * (edgeVertices.getX(j) + 0.5);
              points[i++] = corner[1] + size * (edgeVertices.getY(j) + 0.5);
              points[i++] = corner[2] + size * (edgeVertices.getZ(j) + 0.5);
            }
          }
          outlines.geometry.dispose();
          outlines.geometry = new THREE.BufferGeometry().setAttribute("position", new THREE.BufferAttribute(points, 3));
          outlines.visible = points.length > 0;
          if (outlines.visible) outlines.computeLineDistances();
        }
        qualityThreshold = lodThresholds[detail] ?? lodThresholds[0];
        if (shouldReset) reset();
        else updateDisplay();
      },
    };
    return () => {
      viewRef.current = null;
      observer.disconnect();
      controls.removeEventListener("change", cameraChanged);
      controls.dispose();
      canvas.removeEventListener("pointerdown", down);
      canvas.removeEventListener("pointermove", move);
      canvas.removeEventListener("pointerup", up);
      canvas.removeEventListener("pointercancel", cancel);
      canvas.removeEventListener("pointerleave", leave);
      cancelAnimationFrame(drawHandle);
      voxelMesh?.dispose();
      for (const resource of [geometry, edges, outlines.geometry, voxelMaterial, floorGeometry, floorMaterial, neutral, selected, edge,
                              selectedEdge, inspectedEdge, hoverEdge, focusEdge, ghostMaterial, grid.geometry, grid.material]) {
        resource.dispose();
      }
      sun.shadow.dispose();
      renderer.dispose();
      canvas.remove();
    };
  }, []);

  useEffect(() => {
    callbacks.current = { onInspect, onPickRegion, hoverRegion };
    viewRef.current?.showRegion(regionBounds ?? null);
  }, [onInspect, onPickRegion, hoverRegion, regionBounds]);

  useEffect(() => {
    viewRef.current?.update(cubes, cellSize, inspected, ghosts, quality);
  }, [cubes, cellSize, inspected, ghosts, quality]);

  return <div className="viewport-scene">
    <div className="scene-surface" ref={surfaceRef} style={{ position: "absolute", inset: 0 }} />
    {unavailable && <p className="scene-error" role="status">三维视图需要浏览器支持 WebGL 2。</p>}
    <label className="lod-control"><span>显示细节</span>
      <input aria-label="渲染细节" type="range" min="0" max="3" step="1" value={quality}
        onChange={event => setQuality(Number(event.target.value))}/>
      <output>{lodLabels[quality]}</output></label>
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
