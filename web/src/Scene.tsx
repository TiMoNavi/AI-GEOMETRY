import { useEffect, useId, useMemo, useRef, useState } from "react";
import { Focus, Layers, ZoomIn, ZoomOut } from "lucide-react";
import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import type { Cube, Ghost, Vec3 } from "./replay";
import { cubeBounds, matrix, worldPoint, type Pose } from "./pose";
import type { Bounds } from "./regionPicking";
import { maxProxyLevel, surfaceDisplayLevel } from "./lod";
import { buildDisplayTree, pickDisplayLeaf, storedResolution, visibleProxies } from "./visibleLod";
import { partKey, useSurfaceCut, type DisplayFocus, type DisplaySnapshot, type SurfaceCut } from "./displaySurface";
import { pickSurfaceCut, surfaceCutMeshes } from "./surfaceCutMeshes";
import type { VoxelPart } from "./surfaceVoxels";

const lodThresholds = [12, 160, 16, 4];
const lodLabels = ["自动", "粗", "标准", "细"];

interface SceneProps {
  cubes: Cube[];
  cellSize: number;
  inspected: string | null;
  onInspect: (id: string | null) => void;
  onPickRegion?: (cube: Cube) => void;
  onPickSurface?: (entityId: string) => void;
  hoverRegion?: (cube: Cube) => Bounds | null;
  regionBounds?: Bounds | null;
  ghosts?: Ghost[];
  surface?: THREE.Group;
  surfaceAngle?: unknown;
  displaySnapshot?: DisplaySnapshot;
  displayFocus?: DisplayFocus;
  mixedSurface?: boolean;
  onMixedSurfaceChange?: (value: boolean) => void;
}

interface SceneView {
  update: (cubes: Cube[], cellSize: number, inspected: string | null, ghosts?: Ghost[], quality?: number,
    cut?: SurfaceCut, sourceParts?: VoxelPart[]) => void;
  zoom: (factor: number) => void;
  reset: () => void;
  showRegion: (bounds: Bounds | null) => void;
  setSurface: (group?: THREE.Group) => void;
  setSkinOpacity: (opacity: number) => void;
  draw: () => void;
}

export default function Scene({ cubes, cellSize, inspected, onInspect, ghosts, onPickRegion, onPickSurface, hoverRegion, regionBounds, surface, surfaceAngle, displaySnapshot, displayFocus, mixedSurface, onMixedSurfaceChange }: SceneProps) {
  const surfaceRef = useRef<HTMLDivElement>(null);
  const viewRef = useRef<SceneView | null>(null);
  const callbacks = useRef({ onInspect, onPickRegion, onPickSurface, hoverRegion });
  const [unavailable, setUnavailable] = useState(false);
  const [localMixed, setLocalMixed] = useState(() => new URLSearchParams(location.search).get("surface") === "mixed");
  const mixed = mixedSurface ?? localMixed;
  const detailId = useId();
  const opacityId = useId();
  const [skinOpacity, setSkinOpacity] = useState(.69);
  function toggleMixed() {
    setLocalMixed(!mixed);
    onMixedSurfaceChange?.(!mixed);
    const url = new URL(location.href);
    url.searchParams.set("surface", mixed ? "voxel" : "mixed");
    window.history.replaceState(window.history.state, "", url);
  }
  const [quality, setQuality] = useState<number | null>(null);
  const resolution = useMemo(() => storedResolution(cubes, cellSize), [cubes, cellSize]);
  const level = displaySnapshot && resolution && surfaceDisplayLevel(resolution.roots, quality, new URLSearchParams(location.search));
  const maxQuality = level ? 6 : lodThresholds.length - 1;
  const activeQuality = level?.level ?? Math.min(quality ?? 0, maxQuality);
  const qualityLabel = level ? `第 ${level.level} 层 · D${level.depth}` : lodLabels[activeQuality];
  const metres = (n: number) => Number(n.toPrecision(6)).toString();
  const widthRange = (min: number, max: number) => min === max ? `${metres(min)} m` : `${metres(min)}–${metres(max)} m`;
  const preview = useSurfaceCut(displaySnapshot, level?.max ?? null, level?.depth, displayFocus);
  const focusedCut = preview?.result?.parts.find(p => p.key === displayFocus?.key);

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
    const intersects = (corner: Vec3, size: number, max?: Vec3) => {
      bounds.min.fromArray(corner);
      if (max) bounds.max.fromArray(max);
      else bounds.max.copy(bounds.min).addScalar(size);
      return frustum.intersectsBox(bounds);
    };
    const orientations = new WeakMap<Pose, THREE.Quaternion>();
    function placeCenter(object: THREE.Object3D, center: Vec3, pose?: Pose) {
      if (!pose) {
        object.position.fromArray(center);
        object.quaternion.identity();
        return;
      }
      let quaternion = orientations.get(pose);
      if (!quaternion) {
        const [a, b, c] = matrix(pose.axes);
        const r = new THREE.Matrix4().set(...a, 0, ...b, 0, ...c, 0, 0, 0, 0, 1);
        quaternion = new THREE.Quaternion().setFromRotationMatrix(r);
        orientations.set(pose, quaternion);
      }
      object.position.fromArray(worldPoint(pose, center));
      object.quaternion.copy(quaternion);
    }
    function placeCube(object: THREE.Object3D, corner: Vec3, size: number, pose?: Pose) {
      object.scale.setScalar(size);
      placeCenter(object, corner.map(x => x + size / 2) as Vec3, pose);
    }
    let currentInspected: string | null = null;
    let currentGhosts: Ghost[] = [];
    let framedModels = "";
    let sourceGroup: THREE.Group | undefined;
    let fitRadius = 0;
    let qualityThreshold = lodThresholds[0];
    let automaticRoots = tree;
    let surfaceCut: SurfaceCut | undefined;
    let cutSource: VoxelPart[] | undefined;
    let cutMeshes: ReturnType<typeof surfaceCutMeshes> | undefined;
    let skinAlpha = .69;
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
        const center = box.min.map((v, i) => v + (box.max[i] - v) / 2) as Vec3;
        placeCenter(line, center, box.pose);
        line.scale.set(box.max[0] - box.min[0], box.max[1] - box.min[1], box.max[2] - box.min[2]);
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
      const proxies = visibleProxies(automaticRoots, size =>
        maxProxyLevel(cellPixels * size / cell, qualityThreshold), intersects);
      const cutBoxCount = cutMeshes?.boxCount ?? 0;
      canvas.dataset.mixedSourceFaces = String(cutMeshes?.triangleCount ?? 0);
      canvas.dataset.displayProxyCount = String(proxies.length + cutBoxCount);
      canvas.dataset.modelProxyCount = String(proxies.filter(proxy => proxy.model).length + cutBoxCount);
      canvas.dataset.surfaceCellCount = String(surfaceCut?.parts.reduce((n,p) => n + p.cellCount, 0) ?? 0);
      canvas.dataset.surfaceWidthMin = String(surfaceCut?.actualMin ?? "");
      canvas.dataset.surfaceWidthMax = String(surfaceCut?.actualMax ?? "");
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
          placeCube(instance, proxy.corner, proxy.size, proxy.pose);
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
        placeCube(mesh, proxy.corner, proxy.size, proxy.pose);
        mesh.material = proxy.selected ? selected : neutral;
        const outline = mesh.children[0] as THREE.LineSegments<THREE.EdgesGeometry, THREE.LineBasicMaterial>;
        outline.material = proxy.ids.includes(currentInspected ?? "") ? inspectedEdge :
          proxy.selected ? selectedEdge : edge;
      }
      draw();
    };
    const reset = () => {
      fitRadius = 0;
      if (sourceGroup || framedModels) {
        const box = new THREE.Box3();
        if (sourceGroup) box.setFromObject(sourceGroup);
        const point = new THREE.Vector3();
        for (const cube of currentCubes) {
          const b = cubeBounds(cube.worldPose, cube.localCorner ?? cube.corner, cube.size ?? cell);
          box.expandByPoint(point.fromArray(b.min));
          box.expandByPoint(point.fromArray(b.max));
        }
        const sphere = box.getBoundingSphere(new THREE.Sphere());
        controls.target.copy(sphere.center);
        fitRadius = Math.max(cell, sphere.radius);
      } else controls.target.set(1.5 * cell, 1.5 * cell, 2.25 * cell);
      if (sourceGroup?.userData.viewFrom) camera.position.fromArray(sourceGroup.userData.viewFrom);
      else if (sourceGroup && !sourceGroup.userData.motion) camera.position.set(2, -12, 4.5);
      else camera.position.set(7.8, -8.8, 7.9);
      camera.position.multiplyScalar(Math.max(cell, fitRadius / 4)).add(controls.target);
      // A submillimetre leaf can be closer than the usual 1 cm near plane.
      camera.near = Math.min(.01, Math.max(cell, fitRadius) / 100);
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
    function pointRay(event: PointerEvent) {
      const bounds = canvas.getBoundingClientRect();
      pointer.set((event.clientX - bounds.left) / bounds.width * 2 - 1,
                  -(event.clientY - bounds.top) / bounds.height * 2 + 1);
      camera.updateMatrixWorld();
      ray.setFromCamera(pointer, camera);
    }
    function pick(event: PointerEvent) {
      pointRay(event);
      const origin = ray.ray.origin.toArray() as Vec3, direction = ray.ray.direction.toArray() as Vec3;
      const hit = cutMeshes ? pickSurfaceCut(cutMeshes.root, ray.ray, camera.near, camera.far) : null;
      let id = pickDisplayLeaf(cutMeshes ? automaticRoots : tree, origin, direction, camera.near,
        hit?.distance ?? camera.far);
      if (!id && hit) {
        const tolerance = Math.max(1e-9, Math.abs(hit.distance) * 1e-10);
        id = pickDisplayLeaf(tree, origin, direction, Math.max(camera.near, hit.distance - tolerance),
          camera.far, root => root.partKey === hit.key && !root.interior);
      }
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
        if (sourceGroup && callbacks.current.onPickSurface) {
          pointRay(event);
          const hit = ray.intersectObject(sourceGroup, true).find(({object}) =>
            object.visible && object instanceof THREE.Mesh && typeof object.userData.entityId === "string");
          if (hit) callbacks.current.onPickSurface(hit.object.userData.entityId);
        } else {
          const cube = pick(event);
          callbacks.current.onInspect(cube?.id ?? null);
          if (cube) callbacks.current.onPickRegion?.(cube);
        }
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
      setSkinOpacity(value) { skinAlpha = value; cutMeshes?.setSkinOpacity(value); draw(); },
      reset, zoom,
      draw,
      setSurface(group) {
        if (sourceGroup === group) return;
        const fit = !group || !sourceGroup || group.userData.framingKey !== sourceGroup.userData.framingKey;
        if (sourceGroup) scene.remove(sourceGroup);
        sourceGroup = group;
        if (group) scene.add(group);
        controls.maxPolarAngle = group ? Math.PI : Math.PI / 2 - 0.04;
        canvas.setAttribute("aria-label", group ? "三维源曲面场景，Z 轴向上" : "三维方块场景，Z 轴向上");
        if (fit) reset();
        else {
          camera.updateMatrixWorld();
          const frustum = new THREE.Frustum().setFromProjectionMatrix(
            new THREE.Matrix4().multiplyMatrices(camera.projectionMatrix, camera.matrixWorldInverse));
          if (group && !frustum.intersectsBox(new THREE.Box3().setFromObject(group))) reset();
          else draw();
        }
      },
      showRegion(box) {
        setOutline(focusOutline, box);
        updateHover(hovered);
      },
      update(items, size, inspectedId, ghostCorners = [], detail = 0, cut, sourceParts) {
        let shouldReset = size !== cell;
        const changed = items !== currentCubes || size !== cell;
        if (changed) {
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
          for (const { corner, size, pose } of ghostCorners) {
            for (let j = 0; j < edgeVertices.count; j++) {
              const vertex: Vec3 = [corner[0] + size * (edgeVertices.getX(j) + 0.5),
                corner[1] + size * (edgeVertices.getY(j) + 0.5), corner[2] + size * (edgeVertices.getZ(j) + 0.5)];
              points.set(pose ? worldPoint(pose, vertex) : vertex, i);
              i += 3;
            }
          }
          outlines.geometry.dispose();
          outlines.geometry = new THREE.BufferGeometry().setAttribute("position", new THREE.BufferAttribute(points, 3));
          if (points.length) outlines.computeLineDistances();
        }
        outlines.visible = ghostCorners.length > 0 && !sourceParts;
        const stored = tree.some(root => root.stored);
        if (changed || cut !== surfaceCut || sourceParts !== cutSource) {
          if (cutMeshes) { scene.remove(cutMeshes.root); cutMeshes.release(); cutMeshes = undefined; }
          surfaceCut = cut;
          cutSource = sourceParts;
          const replaced = new Set(cut?.parts.map(p => p.key));
          automaticRoots = tree.filter(root => !root.interior && !(root.partKey && replaced.has(root.partKey)));
          if (cut) {
            const samples = new Map<string, Cube>();
            for (const c of items) if (c.partId) samples.set(partKey(c), c);
            cutMeshes = surfaceCutMeshes(cut, samples, sourceParts);
            cutMeshes.setSkinOpacity(skinAlpha);
            scene.add(cutMeshes.root);
          }
        }
        qualityThreshold = stored ? lodThresholds[0] : lodThresholds[detail] ?? lodThresholds[0];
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
      cutMeshes?.release();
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
    callbacks.current = { onInspect, onPickRegion, onPickSurface, hoverRegion };
    viewRef.current?.showRegion(regionBounds ?? null);
  }, [onInspect, onPickRegion, onPickSurface, hoverRegion, regionBounds]);

  useEffect(() => {
    viewRef.current?.update(cubes, cellSize, inspected, ghosts, activeQuality, preview?.result,
      mixed ? preview?.sourceParts : undefined);
  }, [cubes, cellSize, inspected, ghosts, activeQuality, preview?.result, preview?.sourceParts, mixed]);

  useEffect(() => { viewRef.current?.setSurface(surface); }, [surface]);
  useEffect(() => { viewRef.current?.setSkinOpacity(skinOpacity); }, [skinOpacity]);
  useEffect(() => { viewRef.current?.draw(); }, [surfaceAngle]);

  return <div className="viewport-scene">
    <div className="scene-surface" ref={surfaceRef} style={{ position: "absolute", inset: 0 }} />
    {unavailable && <p className="scene-error" role="status">三维视图需要浏览器支持 WebGL 2。</p>}
    {!surface && <div className="lod-control"><label htmlFor={detailId}>显示细节</label>
      <input id={detailId} aria-label="渲染细节" type="range" min="0" max={maxQuality} step="1" value={activeQuality} aria-valuetext={qualityLabel}
        onChange={event => setQuality(Number(event.target.value))}/>
      <output>{qualityLabel}</output>
      {level && <small>目标格宽 {widthRange(level.min, level.max)}</small>}
      {focusedCut?.detail && <small title={`部件局部坐标范围（m） ${focusedCut.detail.min.map(metres).join(", ")} 至 ${focusedCut.detail.max.map(metres).join(", ")}`}>
        选区邻域 {metres(focusedCut.detail.width)} m · 外围 {metres(focusedCut.width)} m</small>}
      {resolution && <small>已存最深 D{resolution.depth} · 最细 {metres(resolution.finest)} m</small>}
      {displaySnapshot && <small role="status">{preview.error ? `当前精度计算失败 · ${preview.error}` : preview.pending
        ? (preview.result ? "正在计算 · 保持上一档" : "正在计算曲面格…") : preview.result
        ? (preview.result.budgetLimited ? `预算内局部细化 · 实际 ${widthRange(preview.result.actualMin, preview.result.actualMax)}` : "按源曲面显示")
        : "正在计算曲面格…"}</small>}
      {displaySnapshot && mixed && <><label htmlFor={opacityId}>曲面不透明度</label>
        <input id={opacityId} aria-label="曲面不透明度" type="range" min="0" max="100" step="1"
          value={Math.round(skinOpacity * 100)} onChange={e => setSkinOpacity(Number(e.target.value) / 100)}/>
        <output>{Math.round(skinOpacity * 100)}%</output></>}
      </div>}
    <div className="scene-tools" role="toolbar" aria-label="场景视角">
      {displaySnapshot && !surface && <button type="button" aria-label="叠加源曲面" title="叠加源曲面"
        aria-pressed={mixed} onClick={toggleMixed}><Layers size={17}/></button>}
      <button type="button" title="放大" aria-label="放大" disabled={unavailable}
        onClick={() => viewRef.current?.zoom(1.25)}><ZoomIn size={17} /></button>
      <button type="button" title="缩小" aria-label="缩小" disabled={unavailable}
        onClick={() => viewRef.current?.zoom(0.8)}><ZoomOut size={17} /></button>
      <button type="button" title="复位视角" aria-label="复位视角" disabled={unavailable}
        onClick={() => viewRef.current?.reset()}><Focus size={17} /></button>
    </div>
  </div>;
}
