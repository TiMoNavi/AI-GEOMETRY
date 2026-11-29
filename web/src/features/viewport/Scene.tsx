import { useContext, useEffect, useId, useMemo, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { Focus, Layers, SlidersHorizontal, ZoomIn, ZoomOut } from "lucide-react";
import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import type { Cube, Ghost, Vec3 } from "../../model/replay";
import { cubeBounds, matrix, worldPoint, type Pose } from "../../geometry/pose";
import { parentCellBounds, subdivisionLines, type Bounds } from "../../geometry/regionPicking";
import { maxProxyLevel, surfaceDisplayLevel } from "../../geometry/lod";
import { buildDisplayTree, pickDisplayLeaf, storedResolution, visibleProxies } from "../../geometry/visibleLod";
import { partKey, useSurfaceCut, type DisplayFocus, type DisplaySnapshot, type SurfaceCut } from "./displaySurface";
import { pickSurfaceCut, surfaceCutMeshes } from "./surfaceCutMeshes";
import type { VoxelPart } from "../../geometry/surfaceVoxels";
import type { VisualizationReceipt } from "../../model/visualization";
import { ReviewCubeIndex, reviewStyle, reviewTargets as makeReviewTargets, type ReviewStyle } from "./reviewTargets";
import { actionNames, reasonNames } from "../history/operationEventText";
import { ViewportControlsHost } from "./ViewportControlsHost";
import { SidebarSection } from "../../components/ui/sidebar-section";
import "./viewportControls.css";

export interface ReviewTarget {
  entityId: string;
  partId?: string;
  depth?: number;
  morton?: number;
  includeDescendants?: boolean;
  localBounds?: Bounds;
  worldPose?: Pose;
  role?: "subject" | "moving" | "obstacle" | "surface" | "recursive";
  state?: string;
  reason?: string;
  traversal?: boolean;
}

export interface ReviewEvidence {
  points?: Vec3[];
  segments?: [Vec3, Vec3][];
  guideSegments?: [Vec3, Vec3][];
  datumDirections?: [Vec3, Vec3][];
  datumPlanes?: Vec3[][];
  polygons?: Vec3[][];
  xySegments?: [[number, number], [number, number]][];
}

const lodThresholds = [12, 160, 16, 4];
const lodLabels = ["自动", "粗", "标准", "细"];
interface SceneProps {
  cubes: Cube[];
  cellSize: number;
  inspected: string | null;
  onInspect: (id: string | null) => void;
  onPickRegion?: (cube: Cube) => void;
  onPickSurface?: (entityId: string) => void;
  onPickLeaf?: (id: string) => void;
  hoverRegion?: (cube: Cube) => Bounds | null;
  regionBounds?: Bounds | null;
  ghosts?: Ghost[];
  surface?: THREE.Group;
  surfaceAngle?: unknown;
  displaySnapshot?: DisplaySnapshot;
  displayFocus?: DisplayFocus;
  visualization?: VisualizationReceipt | null;
  targetLabel?: string;
  onReviewReady?: (receipt: VisualizationReceipt, issue?: string) => void;
  mixedSurface?: boolean;
  onMixedSurfaceChange?: (value: boolean) => void;
  regionControls?: ReactNode;
}

interface SceneView {
  update: (cubes: Cube[], cellSize: number, inspected: string | null, ghosts?: Ghost[], quality?: number,
    cut?: SurfaceCut, sourceParts?: VoxelPart[], reviewTargets?: ReviewTarget[], reviewEvidence?: ReviewEvidence | null) => number;
  afterDraw: (callback: (() => void) | null) => void;
  zoom: (factor: number) => void;
  reset: () => void;
  setView: (axis: Vec3) => void;
  showRegion: (bounds: Bounds | null) => void;
  setSurface: (group?: THREE.Group) => void;
  setSkinOpacity: (opacity: number) => void;
  draw: () => void;
}

const cubeCorners: Vec3[] = [
  [-1, -1, -1], [1, -1, -1], [1, 1, -1], [-1, 1, -1],
  [-1, -1, 1], [1, -1, 1], [1, 1, 1], [-1, 1, 1],
];

const cubeFaces = [
  { label: "+X", axis: [1, 0, 0] as Vec3, corners: [1, 2, 6, 5], color: "#dc735d" },
  { label: "−X", axis: [-1, 0, 0] as Vec3, corners: [0, 4, 7, 3], color: "#c45d4a" },
  { label: "+Y", axis: [0, 1, 0] as Vec3, corners: [2, 3, 7, 6], color: "#69a987" },
  { label: "−Y", axis: [0, -1, 0] as Vec3, corners: [0, 1, 5, 4], color: "#4e936f" },
  { label: "+Z", axis: [0, 0, 1] as Vec3, corners: [4, 5, 6, 7], color: "#648bc8" },
  { label: "−Z", axis: [0, 0, -1] as Vec3, corners: [0, 3, 2, 1], color: "#4f74ae" },
];

function OrientationCube({ quaternion, setView }: { quaternion: number[]; setView: (axis: Vec3) => void }) {
  const inverse = useMemo(() => new THREE.Quaternion(...quaternion).invert(), [quaternion]);
  const projected = cubeCorners.map(point => new THREE.Vector3(...point).applyQuaternion(inverse));
  const visible = cubeFaces.map(face => {
    const normal = new THREE.Vector3(...face.axis).applyQuaternion(inverse);
    const points = face.corners.map(index => projected[index]);
    const area = Math.abs(points.reduce((sum, point, index) => {
      const next = points[(index + 1) % points.length];
      return sum + point.x * next.y - next.x * point.y;
    }, 0));
    return { ...face, points, depth: points.reduce((sum, point) => sum + point.z, 0) / points.length,
      visible: normal.z > 0.001 && area > 0.002 };
  }).filter(face => face.visible).sort((a, b) => a.depth - b.depth);
  const coordinate = (point: THREE.Vector3) => [42 + point.x * 18, 42 - point.y * 18];
  return <div className="orientation-control" role="group" aria-label="视角方向">
    <svg viewBox="0 0 84 84" aria-label="点击立方体切换方向视图">
      {visible.map(face => {
        const points = face.points.map(point => coordinate(point).join(",")).join(" ");
        const center = coordinate(face.points.reduce((sum, point) => sum.add(point), new THREE.Vector3())
          .multiplyScalar(1 / face.points.length));
        return <g key={face.label} role="button" tabIndex={0} aria-label={`从 ${face.label} 方向查看`}
          onClick={() => setView(face.axis)} onKeyDown={event => {
            if (event.key === "Enter" || event.key === " ") { event.preventDefault(); setView(face.axis); }
          }}>
          <polygon points={points} fill={face.color}/>
          <text x={center[0]} y={center[1]}>{face.label}</text>
        </g>;
      })}
    </svg>
    <small>+Z 向上</small>
    {visible.length < 3 && <div className="orientation-axis-buttons" aria-label="其他标准视角">
      {cubeFaces.map(face => <button type="button" key={face.label} title={`从 ${face.label} 方向查看`}
        aria-label={`从 ${face.label} 方向查看`} onClick={() => setView(face.axis)}>{face.label}</button>)}
    </div>}
  </div>;
}

export default function Scene({ cubes, cellSize, inspected, onInspect, ghosts, onPickRegion, onPickSurface, onPickLeaf, hoverRegion,
  regionBounds, surface, surfaceAngle, displaySnapshot, displayFocus, mixedSurface, onMixedSurfaceChange, regionControls,
  visualization = null, targetLabel, onReviewReady }: SceneProps) {
  const surfaceRef = useRef<HTMLDivElement>(null);
  const controlsHost = useContext(ViewportControlsHost);
  const [gridSpacing, setGridSpacing] = useState(cellSize);
  const viewRef = useRef<SceneView | null>(null);
  const callbacks = useRef({ onInspect, onPickRegion, onPickSurface, onPickLeaf, hoverRegion });
  const [unavailable, setUnavailable] = useState(false);
  const [cameraOrientation, setCameraOrientation] = useState([0, 0, 0, 1]);
  const [localMixed, setLocalMixed] = useState(() => new URLSearchParams(location.search).get("surface") === "mixed");
  const mixed = mixedSurface ?? localMixed;
  const detailId = useId();
  const opacityId = useId();
  const [skinOpacity, setSkinOpacity] = useState(.69);
  const [isolatePart, setIsolatePart] = useState(false);
  const trace = visualization?.decision && !visualization.traversal_event ? undefined : visualization?.operation_trace;
  const reviewPart = trace?.part_id;
  const reviewEntity = trace?.entity_id;
  const partCubes = useMemo(() => reviewPart ? cubes.filter(c => c.entityId === reviewEntity && c.partId === reviewPart) : [],
    [cubes, reviewEntity, reviewPart]);
  const reviewParts = JSON.stringify([...new Set((visualization?.targets ?? []).flatMap(target =>
    target.part_id ? [JSON.stringify([target.entity_id, target.part_id])] : []))].sort());
  const reviewPartCubes = useMemo(() => {
    const keys = new Set<string>(JSON.parse(reviewParts));
    return keys.size ? cubes.filter(cube => cube.partId && keys.has(partKey(cube))) : [];
  }, [cubes, reviewParts]);
  const isolated = !!(isolatePart && (trace ? partCubes.length : reviewPartCubes.length));
  const sceneCubes = isolated ? trace ? partCubes : reviewPartCubes : cubes;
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
  // A replay displays the recorded cells, independent of the interactive display tessellation.
  const preview = useSurfaceCut(visualization ? undefined : displaySnapshot, level?.max ?? null, level?.depth, displayFocus);
  const focusedCut = preview?.result?.parts.find(p => p.key === displayFocus?.key);
  const [chosenLayer, setChosenLayer] = useState<{receipt: VisualizationReceipt; depth: number} | null>(null);
  const recordedLayers = useMemo(() => [...new Set(visualization?.cells?.map(cell => cell.depth))].sort((a,b) => a-b), [visualization]);
  const visibleLayer = chosenLayer && chosenLayer.receipt === visualization ? chosenLayer.depth : recordedLayers[recordedLayers.length - 1];
  const visibleCells = useMemo(() => visualization?.cells?.filter(cell => cell.depth === visibleLayer) ?? [], [visualization, visibleLayer]);
  const reviewTargets = useMemo<ReviewTarget[]>(() => surface || !visualization ? [] :
    makeReviewTargets(visualization, visibleCells), [visualization, visibleCells, surface]);
  const reviewEvidence = useMemo<ReviewEvidence | null>(() => {
    const evidence = visualization?.evidence;
    return evidence ? {points: evidence.points, segments: evidence.segments, guideSegments: evidence.guide_segments,
      datumDirections: evidence.datum_directions,
      datumPlanes: evidence.datum_planes,
      polygons: evidence.polygons,
      xySegments: evidence.xy_segments} : null;
  }, [visualization]);

  useEffect(() => {
    const surface = surfaceRef.current;
    if (!surface) return;
    const darkViewport = Boolean(surface.closest('.editor-shell-flat[data-theme="dark"]'));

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
    canvas.style.width = "100%";
    canvas.style.height = "100%";
    canvas.style.touchAction = "none";
    surface.appendChild(canvas);
    renderer.setClearColor(0xffffff, 0);
    renderer.shadowMap.enabled = true;
    renderer.shadowMap.type = THREE.PCFSoftShadowMap;

    const scene = new THREE.Scene();
    const camera = new THREE.OrthographicCamera(-1, 1, 1, -1, 0.01, 90);
    camera.up.set(0, 0, 1);
    const controls = new OrbitControls(camera, canvas);
    controls.minPolarAngle = 0;
    controls.maxPolarAngle = Math.PI;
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

    const gridMaterial = new THREE.ShaderMaterial({
      defines: darkViewport ? { DARK_WORKBENCH_GRID: 1 } : {},
      uniforms: {
        inverseProjectionMatrix: { value: camera.projectionMatrixInverse.clone() },
        cameraWorld: { value: camera.matrixWorld.clone() },
        gridProjection: { value: camera.projectionMatrix.clone() },
        gridView: { value: camera.matrixWorldInverse.clone() },
        gridSpacing: { value: 0.25 },
        gridHeight: { value: -0.003 },
        gridTarget: { value: new THREE.Vector2() },
      },
      vertexShader: `
        varying vec2 screenUv;
        void main() {
          screenUv = position.xy * 0.5 + 0.5;
          gl_Position = vec4(position.xy, 1.0, 1.0);
        }
      `,
      fragmentShader: `
        uniform mat4 inverseProjectionMatrix;
        uniform mat4 cameraWorld;
        uniform mat4 gridProjection;
        uniform mat4 gridView;
        uniform float gridSpacing;
        uniform float gridHeight;
        uniform vec2 gridTarget;
        varying vec2 screenUv;
        float lineAt(vec2 coordinate) {
          vec2 distanceToLine = abs(fract(coordinate - 0.5) - 0.5) / fwidth(coordinate);
          return 1.0 - smoothstep(0.65, 1.35, min(distanceToLine.x, distanceToLine.y));
        }
        void main() {
          vec2 ndc = screenUv * 2.0 - 1.0;
          vec4 nearView = inverseProjectionMatrix * vec4(ndc, -1.0, 1.0);
          vec4 farView = inverseProjectionMatrix * vec4(ndc, 1.0, 1.0);
          nearView /= nearView.w;
          farView /= farView.w;
          vec3 origin = (cameraWorld * vec4(nearView.xyz, 1.0)).xyz;
          vec3 direction = normalize((cameraWorld * vec4(farView.xyz - nearView.xyz, 0.0)).xyz);
          if (abs(direction.z) < 0.000001) discard;
          float distanceAlongRay = (gridHeight - origin.z) / direction.z;
          bool beforeNearPlane = distanceAlongRay <= 0.0 && direction.z < 0.0 && cameraWorld[3].z > gridHeight;
          if (distanceAlongRay <= 0.0 && !beforeNearPlane) discard;
          vec3 pointOnGrid = origin + direction * distanceAlongRay;
          vec4 clip = gridProjection * gridView * vec4(pointOnGrid, 1.0);
          float depth = clip.z / clip.w * 0.5 + 0.5;
          if (depth < 0.0 && !beforeNearPlane) discard;
          gl_FragDepth = beforeNearPlane || depth > 1.0 ? 0.999999 : depth;

          float minor = lineAt(pointOnGrid.xy / gridSpacing);
          float major = lineAt(pointOnGrid.xy / (gridSpacing * 10.0));
          float fade = 1.0 - smoothstep(gridSpacing * 140.0, gridSpacing * 260.0,
            length(pointOnGrid.xy - gridTarget));
          float xAxis = 1.0 - smoothstep(fwidth(pointOnGrid.y) * 0.65, fwidth(pointOnGrid.y) * 1.35,
            abs(pointOnGrid.y));
          float yAxis = 1.0 - smoothstep(fwidth(pointOnGrid.x) * 0.65, fwidth(pointOnGrid.x) * 1.35,
            abs(pointOnGrid.x));
          #ifdef DARK_WORKBENCH_GRID
          vec3 color = mix(vec3(0.10, 0.16, 0.25), vec3(0.23, 0.34, 0.49), major);
          float alpha = max(minor * 0.23, major * 0.41);
          color = mix(color, vec3(0.80, 0.26, 0.19), xAxis);
          alpha = max(alpha, xAxis * 0.78);
          color = mix(color, vec3(0.15, 0.60, 0.37), yAxis);
          alpha = max(alpha, yAxis * 0.78);
          #else
          vec3 color = vec3(0.67, 0.74, 0.71);
          float alpha = minor * 0.20;
          color = mix(color, vec3(0.43, 0.54, 0.51), major);
          alpha = max(alpha, major * 0.39);
          color = mix(color, vec3(0.72, 0.35, 0.31), xAxis);
          alpha = max(alpha, xAxis * 0.75);
          color = mix(color, vec3(0.24, 0.55, 0.40), yAxis);
          alpha = max(alpha, yAxis * 0.75);
          #endif
          if (minor + major + xAxis + yAxis < 0.005 || alpha * fade < 0.012) discard;
          gl_FragColor = vec4(color, alpha * fade);
          #include <tonemapping_fragment>
          #include <colorspace_fragment>
        }
      `,
      transparent: true,
      depthTest: true,
      depthWrite: false,
      toneMapped: true,
    });
    const grid = new THREE.Mesh(new THREE.PlaneGeometry(2, 2), gridMaterial);
    grid.frustumCulled = false;
    grid.renderOrder = 1;
    scene.add(grid);
    const floorGeometry = new THREE.PlaneGeometry(24, 24);
    const floorMaterial = new THREE.ShadowMaterial({ opacity: darkViewport ? 0.37 : 0.13, depthWrite: false });
    const floor = new THREE.Mesh(floorGeometry, floorMaterial);
    floor.receiveShadow = true;
    floor.position.z = -0.0025;
    scene.add(floor);

    const geometry = new THREE.BoxGeometry(1, 1, 1);
    const edges = new THREE.EdgesGeometry(geometry);
    const neutral = new THREE.MeshLambertMaterial({ color: darkViewport ? 0x9eafbf : 0xafbfbe });
    const replayContext = new THREE.MeshLambertMaterial({color: 0xd6dddc, transparent: true, opacity: 0.38,
      depthWrite: false});
    const selected = new THREE.MeshLambertMaterial({ color: 0x59ccaa });
    const edge = new THREE.LineBasicMaterial({ color: darkViewport ? 0x576a7c : 0x668380 });
    const selectedEdge = new THREE.LineBasicMaterial({ color: 0x328b73 });
    const inspectedEdge = new THREE.LineBasicMaterial({ color: 0x164c44 });
    const reviewEdge = new THREE.LineBasicMaterial({ vertexColors: true, depthTest: false, depthWrite: false });
    const reviewBoxGeometry = new THREE.BufferGeometry();
    const reviewWitnessGeometry = new THREE.BufferGeometry();
    const reviewPointGeometry = new THREE.BufferGeometry();
    const reviewGuideGeometry = new THREE.BufferGeometry();
    const datumDirectionGeometry = new THREE.BufferGeometry();
    const datumPlaneGeometry = new THREE.BufferGeometry();
    const datumPlaneOutlineGeometry = new THREE.BufferGeometry();
    const reviewBoxLines = new THREE.LineSegments(reviewBoxGeometry, reviewEdge);
    const reviewWitnessLines = new THREE.LineSegments(reviewWitnessGeometry,
      new THREE.LineBasicMaterial({ color: darkViewport ? 0x6dd4e0 : 0x087f8c, depthTest: false, depthWrite: false }));
    const reviewWitnessPoints = new THREE.Points(reviewPointGeometry,
      new THREE.PointsMaterial({ color: darkViewport ? 0xbcbafb : 0x24215c, size: 13, sizeAttenuation: false,
        depthTest: false, depthWrite: false }));
    const reviewGuideLines = new THREE.LineSegments(reviewGuideGeometry,
      new THREE.LineDashedMaterial({ color: darkViewport ? 0xc49cf0 : 0x6a4c93, dashSize: 0.075, gapSize: 0.045,
        depthTest: false, depthWrite: false }));
    const datumDirectionLines = new THREE.LineSegments(datumDirectionGeometry,
      new THREE.LineDashedMaterial({ color: darkViewport ? 0x839fff : 0x293c9b, dashSize: 0.075, gapSize: 0.045,
        depthTest: false, depthWrite: false }));
    const datumPlaneMesh = new THREE.Mesh(datumPlaneGeometry,
      new THREE.MeshBasicMaterial({color: 0xd8f04a, transparent: true, opacity: 0.54,
        side: THREE.DoubleSide, depthTest: false, depthWrite: false}));
    const datumPlaneOutline = new THREE.LineSegments(datumPlaneOutlineGeometry,
      new THREE.LineDashedMaterial({color: darkViewport ? 0xc197fb : 0x54268a, dashSize: 0.075, gapSize: 0.035,
        depthTest: false, depthWrite: false}));
    reviewBoxLines.renderOrder = 7;
    reviewWitnessLines.renderOrder = 8;
    reviewWitnessPoints.renderOrder = 9;
    reviewGuideLines.renderOrder = 8;
    datumDirectionLines.renderOrder = 8;
    datumPlaneMesh.renderOrder = 6;
    datumPlaneOutline.renderOrder = 9;
    scene.add(reviewBoxLines, datumPlaneMesh, reviewWitnessLines, reviewWitnessPoints, reviewGuideLines,
      datumDirectionLines, datumPlaneOutline);
    const hoverEdge = new THREE.LineBasicMaterial({ color: darkViewport ? 0xffba68 : 0x925805, depthTest: false, depthWrite: false });
    const focusEdge = new THREE.LineBasicMaterial({ color: darkViewport ? 0x739cff : 0x1840a6, depthTest: false, depthWrite: false });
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
    const replayContextVoxelMaterial = voxelMaterial.clone();
    replayContextVoxelMaterial.transparent = true;
    replayContextVoxelMaterial.opacity = 0.32;
    replayContextVoxelMaterial.depthWrite = false;
    let voxelMesh: THREE.InstancedMesh | null = null;
    const reviewVoxelMaterial = new THREE.MeshLambertMaterial({color: 0xffffff, polygonOffset: true,
      polygonOffsetFactor: -1, polygonOffsetUnits: -1});
    let reviewVoxelMesh: THREE.InstancedMesh | null = null;
    // Hatch the selected part where room walls occlude it. The depth buffer keeps
    // the ordinary cell shading on visible faces, and the search box draws last.
    const hiddenPartMaterial = new THREE.MeshBasicMaterial({color: 0xe99828, depthFunc: THREE.GreaterDepth, depthWrite: false});
    hiddenPartMaterial.onBeforeCompile = shader => {
      shader.fragmentShader = shader.fragmentShader.replace("#include <color_fragment>",
        "#include <color_fragment>\nif (mod(gl_FragCoord.x + gl_FragCoord.y, 6.0) > 3.0) discard;");
    };
    let hiddenPartMesh: THREE.InstancedMesh | undefined;
    let showHiddenPart = false;
    const instance = new THREE.Object3D();
    const highlightColor = new THREE.Color(0x197c68);
    const reviewColors = new Map<number, THREE.Color>();
    const reviewLineMaterials = new Map<number, THREE.LineBasicMaterial>();
    const reviewPaintMaterials = new Map<number, THREE.MeshLambertMaterial>();
    const colorForReview = (hex: number) => {
      let color = reviewColors.get(hex);
      if (!color) { color = new THREE.Color(hex); reviewColors.set(hex, color); }
      return color;
    };
    const ghostMaterial = new THREE.LineDashedMaterial({
      color: 0x629487, dashSize: 0.10, gapSize: 0.09, transparent: true, opacity: 0.6, depthWrite: false,
    });
    const objects = new Map<string, THREE.Mesh<THREE.BoxGeometry, THREE.MeshLambertMaterial>>();
    const leaves = new Map<string, Cube>();
    let hovered: Cube | null = null;
    const outlines = new THREE.LineSegments(new THREE.BufferGeometry(), ghostMaterial);
    scene.add(outlines);
    let cell = 0.25;
    let shownGridSpacing = 0;
    let currentCubes: Cube[] = [];
    let tree = buildDisplayTree(currentCubes, cell);
    let reviewIndex: ReviewCubeIndex | undefined;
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
    const currentReviewStyles = new Map<string, ReviewStyle>();
    function styleForIds(ids: string[]) {
      let best: ReviewStyle | undefined;
      for (const id of ids) {
        const candidate = currentReviewStyles.get(id);
        if (candidate && (!best || best.priority < candidate.priority)) best = candidate;
      }
      return best;
    }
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
    let orbitHandle = 0;
    let afterDraw: (() => void) | null = null;
    const drawFrame = () => {
      drawHandle = 0;
      camera.updateMatrixWorld();
      gridMaterial.uniforms.inverseProjectionMatrix.value.copy(camera.projectionMatrixInverse);
      gridMaterial.uniforms.cameraWorld.value.copy(camera.matrixWorld);
      gridMaterial.uniforms.gridProjection.value.copy(camera.projectionMatrix);
      gridMaterial.uniforms.gridView.value.copy(camera.matrixWorldInverse);
      gridMaterial.uniforms.gridTarget.value.set(controls.target.x, controls.target.y);
      const height = surface.getBoundingClientRect().height;
      const pixelsPerMetre = height * camera.zoom / (camera.top - camera.bottom);
      const smallestReadable = Math.max(1, 3 / Math.max(1e-12, cell * pixelsPerMetre));
      const level = THREE.MathUtils.clamp(Math.ceil(Math.log2(smallestReadable)), 0, 30);
      const spacing = cell * 2 ** level;
      gridMaterial.uniforms.gridSpacing.value = spacing;
      if (spacing !== shownGridSpacing) {
        shownGridSpacing = spacing;
        setGridSpacing(spacing);
      }
      renderer.render(scene, camera);
      const complete = afterDraw;
      afterDraw = null;
      complete?.();
    };
    const draw = () => {
      if (!drawHandle) drawHandle = requestAnimationFrame(drawFrame);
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
        maxProxyLevel(cellPixels * size / cell, qualityThreshold), intersects,
        proxy => proxy.size > proxy.leafSize && proxy.ids.some(id => currentReviewStyles.has(id)));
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
        voxelMesh.material = currentReviewStyles.size ? replayContextVoxelMaterial : voxelMaterial;
        voxelMesh.count = displayedVoxels.length;
        displayedVoxels.forEach((proxy, index) => {
          placeCube(instance, proxy.corner, proxy.size, proxy.pose);
          instance.updateMatrix();
          voxelMesh!.setMatrixAt(index, instance.matrix);
          voxelMesh!.setColorAt(index, proxy.ids.includes(currentInspected ?? "") && !currentReviewStyles.size
            ? highlightColor : currentReviewStyles.size ? colorForReview(0xe3e7e7) :
            proxy.selected ? selected.color : neutral.color);
        });
        voxelMesh.instanceMatrix.needsUpdate = true;
        if (voxelMesh.instanceColor) voxelMesh.instanceColor.needsUpdate = true;
        voxelMesh.boundingSphere = null;
      }
      const reviewedVoxels = currentReviewStyles.size
        ? displayedVoxels.filter(proxy => styleForIds(proxy.ids)) : [];
      if (reviewedVoxels.length && (!reviewVoxelMesh || reviewVoxelMesh.instanceMatrix.count < reviewedVoxels.length)) {
        if (reviewVoxelMesh) {scene.remove(reviewVoxelMesh); reviewVoxelMesh.dispose();}
        reviewVoxelMesh = new THREE.InstancedMesh(geometry, reviewVoxelMaterial,
          2 ** Math.ceil(Math.log2(reviewedVoxels.length)));
        reviewVoxelMesh.frustumCulled = false;
        reviewVoxelMesh.renderOrder = 3;
        scene.add(reviewVoxelMesh);
      }
      if (reviewVoxelMesh) {
        reviewVoxelMesh.count = reviewedVoxels.length;
        reviewVoxelMesh.visible = reviewedVoxels.length > 0;
        reviewedVoxels.forEach((proxy, index) => {
          placeCube(instance, proxy.corner, proxy.size, proxy.pose);
          instance.updateMatrix();
          reviewVoxelMesh!.setMatrixAt(index, instance.matrix);
          reviewVoxelMesh!.setColorAt(index, colorForReview(styleForIds(proxy.ids)!.fill));
        });
        reviewVoxelMesh.instanceMatrix.needsUpdate = true;
        if (reviewVoxelMesh.instanceColor) reviewVoxelMesh.instanceColor.needsUpdate = true;
        reviewVoxelMesh.boundingSphere = null;
      }
      const highlighted = showHiddenPart ? displayedVoxels.filter(proxy => proxy.ids.some(id => currentReviewStyles.has(id))) : [];
      if (highlighted.length && (!hiddenPartMesh || hiddenPartMesh.instanceMatrix.count < highlighted.length)) {
        if (hiddenPartMesh) {scene.remove(hiddenPartMesh); hiddenPartMesh.dispose();}
        hiddenPartMesh = new THREE.InstancedMesh(geometry, hiddenPartMaterial, 2 ** Math.ceil(Math.log2(highlighted.length)));
        hiddenPartMesh.frustumCulled = false;
        hiddenPartMesh.renderOrder = 4;
        scene.add(hiddenPartMesh);
      }
      if (hiddenPartMesh) {
        hiddenPartMesh.count = highlighted.length;
        hiddenPartMesh.visible = highlighted.length > 0;
        highlighted.forEach((proxy, i) => {
          placeCube(instance, proxy.corner, proxy.size, proxy.pose);
          instance.updateMatrix();
          hiddenPartMesh!.setMatrixAt(i, instance.matrix);
        });
        hiddenPartMesh.instanceMatrix.needsUpdate = true;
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
        const style = styleForIds(proxy.ids);
        if (style && !reviewPaintMaterials.has(style.fill))
          reviewPaintMaterials.set(style.fill, new THREE.MeshLambertMaterial({color: style.fill}));
        mesh.material = style ? reviewPaintMaterials.get(style.fill)! :
          currentReviewStyles.size ? replayContext : proxy.selected ? selected : neutral;
        const outline = mesh.children[0] as THREE.LineSegments<THREE.EdgesGeometry, THREE.LineBasicMaterial>;
        if (style && !reviewLineMaterials.has(style.edge))
          reviewLineMaterials.set(style.edge, new THREE.LineBasicMaterial({color: style.edge}));
        outline.material = style ? reviewLineMaterials.get(style.edge)! :
          currentReviewStyles.size ? inspectedEdge :
          proxy.ids.includes(currentInspected ?? "") ? inspectedEdge :
          proxy.selected ? selectedEdge : edge;
      }
      draw();
    };
    const reset = () => {
      fitRadius = 0;
      camera.up.set(0, 0, 1);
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
      const ratio = Math.min(window.devicePixelRatio || 1, 2);
      const changed = canvas.width !== Math.floor(width * ratio) || canvas.height !== Math.floor(height * ratio) ||
        renderer.getPixelRatio() !== ratio;
      if (changed) renderer.setDrawingBufferSize(width, height, ratio);
      updateDisplay();
      // Resizing clears the WebGL canvas. Paint this size before the browser composites the page.
      if (changed) {
        cancelAnimationFrame(drawHandle);
        drawFrame();
      }
    };
    const zoom = (factor: number) => {
      camera.zoom = THREE.MathUtils.clamp(camera.zoom * factor, controls.minZoom, controls.maxZoom);
      camera.updateProjectionMatrix();
      controls.update();
      updateDisplay();
    };
    const setView = (axis: Vec3) => {
      const direction = new THREE.Vector3(...axis).normalize();
      const distance = Math.max(camera.position.distanceTo(controls.target), Math.max(cell, fitRadius) * 1.8);
      camera.up.set(0, 0, 1);
      if (Math.abs(direction.z) > 0.99) camera.up.set(0, direction.z > 0 ? 1 : -1, 0);
      camera.position.copy(controls.target).addScaledVector(direction, distance);
      camera.lookAt(controls.target);
      camera.updateMatrixWorld();
      controls.update();
      updateDisplay();
    };
    const cameraChanged = () => {
      setCameraOrientation(camera.quaternion.toArray());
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
      cancelAnimationFrame(orbitHandle);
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
        if (sourceGroup && callbacks.current.onPickLeaf) {
          pointRay(event);
          const proxies = sourceGroup.getObjectsByProperty("isInstancedMesh", true).filter(o => o.userData.cellIds);
          const hit = ray.intersectObjects(proxies, false)[0];
          if (hit?.instanceId != null) callbacks.current.onPickLeaf(hit.object.userData.cellIds[hit.instanceId]);
        } else if (sourceGroup && callbacks.current.onPickSurface) {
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
      reset, zoom, setView,
      draw,
      afterDraw(callback) { afterDraw = callback; if (callback) draw(); },
      setSurface(group) {
        if (sourceGroup === group) return;
        cancelAnimationFrame(orbitHandle);
        const fit = !group || !sourceGroup || group.userData.framingKey !== sourceGroup.userData.framingKey;
        if (sourceGroup) scene.remove(sourceGroup);
        sourceGroup = group;
        if (group) scene.add(group);
        grid.visible = floor.visible = !group?.userData.hideGround;
        controls.maxPolarAngle = Math.PI;
        canvas.setAttribute("aria-label", group ? "三维源曲面场景，Z 轴向上" : "三维方块场景，Z 轴向上");
        if (fit) reset();
        else {
          camera.updateMatrixWorld();
          const frustum = new THREE.Frustum().setFromProjectionMatrix(
            new THREE.Matrix4().multiplyMatrices(camera.projectionMatrix, camera.matrixWorldInverse));
          if (group && !frustum.intersectsBox(new THREE.Box3().setFromObject(group))) reset();
          else draw();
        }
        if (group?.userData.orbitTo) {
          const from = camera.position.clone().sub(controls.target).normalize();
          const to = new THREE.Vector3().fromArray(group.userData.orbitTo).normalize();
          const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
          const start = performance.now();
          const orbit = (now: number) => {
            const t = reduced ? 1 : Math.min(1, (now - start) / 1500);
            setView(from.clone().lerp(to,t*t*(3-2*t)).normalize().toArray());
            if (t < 1) orbitHandle = requestAnimationFrame(orbit);
          };
          orbitHandle = requestAnimationFrame(orbit);
        }
      },
      showRegion(box) {
        setOutline(focusOutline, box);
        updateHover(hovered);
      },
      update(items, size, inspectedId, ghostCorners = [], detail = 0, cut, sourceParts, targets = [], evidence = null) {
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
          reviewIndex = undefined;
          const ids = Array.from(new Set(items.filter(c => c.partId !== undefined).map(c => c.entityId))).sort();
          const group = ids.length ? JSON.stringify(ids) : "";
          shouldReset ||= framedModels !== group;
          framedModels = group;
        }
        if (size !== cell) {
          cell = size;
        }
        currentInspected = callbacks.current.onPickRegion ? null : inspectedId;
        currentReviewStyles.clear();
        if (targets.length) reviewIndex ??= new ReviewCubeIndex(items);
        const traversal = targets.find(target => target.traversal);
        showHiddenPart = !!traversal && items.some(c => c.entityId !== traversal.entityId || c.partId !== traversal.partId);
        const boxPositions: number[] = [];
        const boxColors: number[] = [];
        let matchedTargets = 0;
        let matchedCell = "";
        let subdivisionLineCount = 0;
        const parentBoxes = new Set<string>();
        const boxEdges = [[0, 1], [1, 2], [2, 3], [3, 0], [4, 5], [5, 6], [6, 7], [7, 4],
          [0, 4], [1, 5], [2, 6], [3, 7]] as const;
        function appendOutline({min, max}: Bounds, pose: Pose | undefined, color: THREE.Color) {
          let corners: Vec3[] = [
            [min[0], min[1], min[2]], [max[0], min[1], min[2]], [max[0], max[1], min[2]], [min[0], max[1], min[2]],
            [min[0], min[1], max[2]], [max[0], min[1], max[2]], [max[0], max[1], max[2]], [min[0], max[1], max[2]],
          ];
          if (pose) corners = corners.map(point => worldPoint(pose, point));
          for (const [start, end] of boxEdges) {
            boxPositions.push(...corners[start], ...corners[end]);
            boxColors.push(color.r, color.g, color.b, color.r, color.g, color.b);
          }
          return Math.min(...corners.map(point => point[2]));
        }
        let projectionHeight = 0;
        for (const target of targets) {
          const targetBounds = new THREE.Box3();
          const style = reviewStyle(target);
          const {matches, pose, bounds: addressBox} = reviewIndex!.resolve(target);
          const sample = matches[0];
          const posedBox = (sample || pose) ? target.localBounds ?? addressBox : undefined;
          const needsBox = target.depth !== undefined || target.traversal || target.localBounds;
          if (target.traversal && target.partId) {
            const context = reviewIndex!.resolve({...target, depth: undefined, morton: undefined,
              localBounds: undefined}).matches;
            for (const cube of context) if (!currentReviewStyles.has(cube.id))
              currentReviewStyles.set(cube.id, {fill: 0xf1a640, edge: 0x9a641b, priority: 1});
          }
          for (const cube of matches) {
            if ((currentReviewStyles.get(cube.id)?.priority ?? -1) <= style.priority)
              currentReviewStyles.set(cube.id, target.state === "expand" ? {...style, fill: 0xf1a640} : style);
            if (!needsBox || posedBox) continue;
            const corner = cube.localCorner ?? cube.corner;
            const width = cube.size ?? size;
            const cubeBox = cubeBounds(cube.worldPose, corner, width);
            targetBounds.expandByPoint(new THREE.Vector3(...cubeBox.min));
            targetBounds.expandByPoint(new THREE.Vector3(...cubeBox.max));
          }
          if (posedBox || !targetBounds.isEmpty() || (!needsBox && sample)) {
            matchedTargets++;
            if (!needsBox) continue;
            if (targets.length === 1 && target.depth !== undefined && target.morton !== undefined)
              matchedCell = target.depth + ":" + target.morton;
            const color = colorForReview(style.edge);
            if (posedBox && pose && target.traversal) {
              const parent = parentCellBounds(posedBox, target.depth, target.morton);
              if (parent) {
                const key = JSON.stringify([target.entityId, target.partId, parent, pose]);
                if (!parentBoxes.has(key)) {
                  appendOutline(parent, pose, colorForReview(0xa1aeb8));
                  parentBoxes.add(key);
                }
              }
            }
            const bounds = posedBox ?? {min: targetBounds.min.toArray() as Vec3, max: targetBounds.max.toArray() as Vec3};
            projectionHeight = appendOutline(bounds, posedBox ? pose : undefined, color);
            if (posedBox) {
              for (const [a, b] of subdivisionLines(posedBox, target.state, target.reason)) {
                boxPositions.push(...(pose ? worldPoint(pose, a) : a), ...(pose ? worldPoint(pose, b) : b));
                boxColors.push(color.r, color.g, color.b, color.r, color.g, color.b);
                subdivisionLineCount++;
              }
            }
          }
        }
        reviewBoxLines.geometry.dispose();
        reviewBoxLines.geometry = new THREE.BufferGeometry().setAttribute("position",
          new THREE.Float32BufferAttribute(boxPositions, 3)).setAttribute("color", new THREE.Float32BufferAttribute(boxColors, 3));
        reviewBoxLines.visible = boxPositions.length > 0;

        const witnessPositions: number[] = [];
        const guidePositions: number[] = [];
        const datumDirectionPositions: number[] = [];
        const datumPlanePositions: number[] = [];
        const datumPlaneEdgePositions: number[] = [];
        const witnessPoints = (evidence?.points ?? []).filter(point => point.length === 3 && point.every(Number.isFinite));
        for (const [start, end] of evidence?.segments ?? []) {
          if (start.every(Number.isFinite) && end.every(Number.isFinite)) {
            witnessPositions.push(...start, ...end);
            witnessPoints.push(start, end);
          }
        }
        for (const [start, end] of evidence?.guideSegments ?? []) {
          if (start.every(Number.isFinite) && end.every(Number.isFinite)) guidePositions.push(...start, ...end);
        }
        for (const [start, end] of evidence?.datumDirections ?? []) {
          if (start.every(Number.isFinite) && end.every(Number.isFinite)) datumDirectionPositions.push(...start, ...end);
        }
        for (const polygon of evidence?.datumPlanes ?? []) {
          if (polygon.length < 3 || polygon.some(point => point.length !== 3 || !point.every(Number.isFinite))) continue;
          const center = polygon.reduce((sum, point) => sum.map((value, axis) => value + point[axis]) as Vec3,
            [0, 0, 0] as Vec3).map(value => value / polygon.length) as Vec3;
          polygon.forEach((point, index) => {
            const next = polygon[(index + 1) % polygon.length];
            datumPlanePositions.push(...center, ...point, ...next);
            datumPlaneEdgePositions.push(...point, ...next);
          });
        }
        for (const polygon of evidence?.polygons ?? []) {
          if (polygon.length < 2 || polygon.some(point => point.length !== 3 || !point.every(Number.isFinite))) continue;
          for (let index = 0; index < polygon.length; index++) {
            witnessPositions.push(...polygon[index], ...polygon[(index + 1) % polygon.length]);
          }
        }
        for (const [start, end] of evidence?.xySegments ?? []) {
          if (start.every(Number.isFinite) && end.every(Number.isFinite)) {
            const lift = Math.max(size * 0.03, 0.002);
            witnessPositions.push(start[0], start[1], projectionHeight + lift,
              end[0], end[1], projectionHeight + lift);
            witnessPoints.push([start[0], start[1], projectionHeight + lift],
              [end[0], end[1], projectionHeight + lift]);
          }
        }
        reviewWitnessLines.geometry.dispose();
        reviewWitnessLines.geometry = new THREE.BufferGeometry().setAttribute("position",
          new THREE.Float32BufferAttribute(witnessPositions, 3));
        reviewWitnessLines.visible = witnessPositions.length > 0;
        reviewWitnessPoints.geometry.dispose();
        reviewWitnessPoints.geometry = new THREE.BufferGeometry().setAttribute("position",
          new THREE.Float32BufferAttribute(witnessPoints.flat(), 3));
        reviewWitnessPoints.visible = witnessPoints.length > 0;
        reviewGuideLines.geometry.dispose();
        reviewGuideLines.geometry = new THREE.BufferGeometry().setAttribute("position",
          new THREE.Float32BufferAttribute(guidePositions, 3));
        if (guidePositions.length) reviewGuideLines.computeLineDistances();
        reviewGuideLines.visible = guidePositions.length > 0;
        datumDirectionLines.geometry.dispose();
        datumDirectionLines.geometry = new THREE.BufferGeometry().setAttribute("position",
          new THREE.Float32BufferAttribute(datumDirectionPositions, 3));
        if (datumDirectionPositions.length) datumDirectionLines.computeLineDistances();
        datumDirectionLines.visible = datumDirectionPositions.length > 0;
        datumPlaneMesh.geometry.dispose();
        datumPlaneMesh.geometry = new THREE.BufferGeometry().setAttribute("position",
          new THREE.Float32BufferAttribute(datumPlanePositions, 3));
        datumPlaneMesh.visible = datumPlanePositions.length > 0;
        datumPlaneOutline.geometry.dispose();
        datumPlaneOutline.geometry = new THREE.BufferGeometry().setAttribute("position",
          new THREE.Float32BufferAttribute(datumPlaneEdgePositions, 3));
        if (datumPlaneEdgePositions.length) datumPlaneOutline.computeLineDistances();
        datumPlaneOutline.visible = datumPlaneEdgePositions.length > 0;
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
        canvas.dataset.reviewBoxes = String(matchedTargets);
      canvas.dataset.reviewMovingTargets = String(targets.filter(target => target.role === "moving").length);
      canvas.dataset.reviewObstacleTargets = String(targets.filter(target => target.role === "obstacle").length);
      canvas.dataset.reviewHighlightedCells = String(currentReviewStyles.size);
        canvas.dataset.reviewCell = matchedCell;
        canvas.dataset.reviewParentBoxes = String(parentBoxes.size);
        canvas.dataset.reviewSubdivisionLines = String(subdivisionLineCount);
        canvas.dataset.reviewSegments = String(evidence?.segments?.length ?? 0);
        canvas.dataset.reviewGuideSegments = String(evidence?.guideSegments?.length ?? 0);
        canvas.dataset.reviewDatumDirections = String(evidence?.datumDirections?.length ?? 0);
        canvas.dataset.reviewDatumPlanes = String(evidence?.datumPlanes?.length ?? 0);
        canvas.dataset.reviewPolygons = String(evidence?.polygons?.length ?? 0);
        canvas.dataset.reviewPoints = String(witnessPoints.length);
        return matchedTargets;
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
      cancelAnimationFrame(orbitHandle);
      voxelMesh?.dispose();
      reviewVoxelMesh?.dispose();
      hiddenPartMesh?.dispose();
      hiddenPartMaterial.dispose();
      reviewLineMaterials.forEach(material => material.dispose());
      reviewPaintMaterials.forEach(material => material.dispose());
      cutMeshes?.release();
      reviewBoxLines.geometry.dispose();
      reviewWitnessLines.geometry.dispose();
      reviewWitnessPoints.geometry.dispose();
      reviewGuideLines.geometry.dispose();
      datumDirectionLines.geometry.dispose();
      datumPlaneMesh.geometry.dispose();
      datumPlaneOutline.geometry.dispose();
      for (const resource of [geometry, edges, outlines.geometry, voxelMaterial, floorGeometry, floorMaterial, neutral, selected, edge,
                              selectedEdge, inspectedEdge, reviewEdge, hoverEdge, focusEdge, ghostMaterial, replayContext,
                              replayContextVoxelMaterial, reviewVoxelMaterial, grid.geometry, gridMaterial,
                              reviewWitnessLines.material, reviewWitnessPoints.material, reviewGuideLines.material,
                              datumDirectionLines.material, datumPlaneMesh.material, datumPlaneOutline.material]) {
        resource.dispose();
      }
      sun.shadow.dispose();
      renderer.dispose();
      canvas.remove();
    };
  }, []);

  useEffect(() => {
    callbacks.current = { onInspect, onPickRegion, onPickSurface, onPickLeaf, hoverRegion };
    viewRef.current?.showRegion(regionBounds ?? null);
  }, [onInspect, onPickRegion, onPickSurface, onPickLeaf, hoverRegion, regionBounds]);

  useEffect(() => {
    const view = viewRef.current;
    if (!view) {
      if (unavailable && visualization) onReviewReady?.(visualization, "浏览器无法绘制 WebGL 场景");
      return;
    }
    const count = view.update(sceneCubes, cellSize, inspected, visualization ? undefined : ghosts, activeQuality, visualization ? undefined : preview?.result,
      mixed && !visualization ? preview?.sourceParts : undefined, reviewTargets, reviewEvidence);
    if (visualization && onReviewReady) view.afterDraw(() => onReviewReady(visualization,
      count < reviewTargets.length ? "当前快照仅匹配了 " + count + "/" + reviewTargets.length + " 个回执目标" : undefined));
    return () => view.afterDraw(null);
  }, [sceneCubes, cellSize, inspected, ghosts, activeQuality, preview?.result, preview?.sourceParts, mixed, reviewTargets, reviewEvidence,
      surface, visualization, unavailable, onReviewReady]);

  useEffect(() => { viewRef.current?.setSurface(surface); }, [surface]);
  useEffect(() => { viewRef.current?.setSkinOpacity(skinOpacity); }, [skinOpacity]);
  useEffect(() => { viewRef.current?.draw(); }, [surfaceAngle]);
  const traceView = trace ? (isolated ? trace.entity_id + "/" + trace.part_id : "room") :
    visualization ? (isolated ? "review-targets" : "review-room") : undefined;
  const pairedTargets = visualization?.targets.filter(target => target.role === "moving" || target.role === "obstacle") ?? [];
  const calculationTargets = pairedTargets.length ? pairedTargets : visualization?.targets ?? [];
  const calculationTitle = visualization?.review_tool === "geometry-measure-cell-clearance" ? "材料格间距 · 比较对象" : {
    "geometry-fit-cell-datum": "拟合候选基准",
    "geometry-measure-cell-datum-angle": "比较拟合基准方向",
    "geometry-measure-cells": "测量部件投影与占地",
    "geometry-transform-datum": "刚体位姿坐标换算",
    capture_view: "场景取景记录",
  }[visualization?.review_tool ?? ""] ?? (calculationTargets.length ? "本步检查对象" : "本步计算结果");
  useEffect(() => { if (traceView) viewRef.current?.reset(); }, [traceView, displaySnapshot?.branch, displaySnapshot?.step]);

  const orientation = <OrientationCube quaternion={cameraOrientation} setView={axis => viewRef.current?.setView(axis)}/>;
  const overlayToggle = displaySnapshot && !surface && !visualization && <button className="camera-overlay-toggle" type="button" aria-label="叠加源曲面" title="叠加源曲面"
        aria-pressed={mixed} onClick={toggleMixed}><Layers size={17}/>{controlsHost && <span>叠加源曲面</span>}</button>;
  const cameraTools = <div className="scene-tools" role="group" aria-label="场景视角">
      {!controlsHost && overlayToggle}
      <button type="button" title="放大" aria-label="放大" disabled={unavailable}
        onClick={() => viewRef.current?.zoom(1.25)}><ZoomIn size={17} /></button>
      <button type="button" title="缩小" aria-label="缩小" disabled={unavailable}
        onClick={() => viewRef.current?.zoom(0.8)}><ZoomOut size={17} /></button>
      <button type="button" title="复位视角" aria-label="复位视角" disabled={unavailable}
        onClick={() => viewRef.current?.reset()}><Focus size={17} /></button>
    </div>;
  const detailControls = !surface && visualization && recordedLayers.length > 0 ? <div className="lod-control"><label>递归记录
      <select aria-label="回放递归层级" value={visibleLayer} onChange={event => setChosenLayer({receipt: visualization, depth: Number(event.target.value)})}>
        {recordedLayers.map(depth => <option key={depth} value={depth}>D{depth}</option>)}
      </select></label><output>D{visibleLayer} · {visibleCells.length} 个记录格</output>
      {!!visualization.omitted_cells && <small>另有 {visualization.omitted_cells} 个格未留存</small>}</div>
    : !surface && !visualization ? <div className="lod-control"><label htmlFor={detailId}>显示细节</label>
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
      </div> : null;

  return <div className="viewport-scene">
    <div className="scene-surface" ref={surfaceRef} style={{ position: "absolute", inset: 0 }} />
    {orientation}{cameraTools}
    {controlsHost ? createPortal(<SidebarSection title="显示设置" icon={<SlidersHorizontal/>} className="viewport-settings">
        <dl className="camera-measures">
          <div><dt>{visualization?.asset_geometry ? "资产原点" : "世界原点"}</dt><dd>(0, 0, 0) m</dd></div>
          <div><dt>场景参考格</dt><dd>{metres(gridSpacing)} m</dd></div>
          <div><dt>主网格线间距</dt><dd>{metres(gridSpacing * 10)} m</dd></div>
        </dl>
        {detailControls}{overlayToggle}{regionControls}
    </SidebarSection>, controlsHost) : <>
      <div className="scene-origin"><strong>{visualization?.asset_geometry ? "资产原点" : "世界原点"}</strong><code>(0, 0, 0) m</code>
        <span>场景参考格 {metres(gridSpacing)} m · 主线 {metres(gridSpacing * 10)} m</span></div>
      {detailControls}
    </>}
    {visualization && !trace && !surface && <div className="trace-subject calculation-subject" aria-label="当前计算对象">
      <strong>{calculationTitle}</strong>
      {visualization.traversal_event && <span aria-label="当前算法动作">
        {actionNames[visualization.traversal_event.action] ?? visualization.traversal_event.action}
        {visualization.traversal_event.reason && " · " + (reasonNames[visualization.traversal_event.reason] ?? visualization.traversal_event.reason)}</span>}
      {calculationTargets.map((target, index) => <span key={target.entity_id + "/" + target.part_id + "/" + index}>
        <i className={target.role === "moving" ? "moving-swatch" : target.role === "obstacle" ? "obstacle-swatch" :
          target.role === "surface" ? "plane-swatch" : "part-swatch"}
          style={target.state && {backgroundColor: "#" + reviewStyle({entityId: target.entity_id,
            role: target.role, state: target.state}).fill.toString(16).padStart(6, "0")}}/>
        {target.candidate_id && (target.state === "select" ? "已入选 " : "查看候选 ") + target.candidate_id + " · "}
        {targetLabel?.split(" ↔ ")[index] || target.part_id || target.entity_id}
        {target.depth !== undefined && ` · D${target.depth} 候选格`}
        {target.depth !== undefined && target.local_bounds_m &&
          ` · 边长 ${metres(target.local_bounds_m.max[0] - target.local_bounds_m.min[0])} m`}
      </span>)}
      {visualization.evidence?.guide_segments?.length ? <span><i className="guide-swatch"/>虚线表示外包格间距下界</span> : null}
      {visualization.evidence?.segments?.length ? <span><i className="witness-swatch"/>{visualization.review_tool === "geometry-measure-cell-clearance"
        ? "实线表示实格材料点见证" : "实线表示回执记录的几何线段"}</span> : null}
      {visualization.evidence?.datum_directions?.length ? <span><i className="datum-direction-swatch"/>蓝色虚线表示拟合候选方向</span> : null}
      {visualization.evidence?.datum_planes?.length ? <span><i className="candidate-plane-swatch"/>黄面与紫色轮廓表示拟合候选范围</span> : null}
      {calculationTargets.some(target => target.role === "moving") &&
        <span><i className="moving-swatch"/>移动侧　<i className="obstacle-swatch"/>固定侧</span>}
      {reviewTargets.some(t => t.traversal && t.worldPose && t.localBounds && (t.depth ?? 0) > 0) &&
        <small>浅灰线框标出当前格所属的父格。</small>}
      {calculationTargets.some(target => target.depth !== undefined) &&
        <small>候选格尺度取自本步回执；周围场景按视口细节显示。</small>}
      {visualization.review_tool === "geometry-measure-cell-datum-angle" &&
        visualization.evidence_summary?.includes("右侧候选基准未完整保存在这条调用回执中") &&
        <small>右侧候选未完整留存，夹角无法确定</small>}
      {visualization.result_summary && <small className="calculation-result">{visualization.result_summary}</small>}
      {visualization.evidence_summary && <small>{visualization.evidence_summary}</small>}
      <button type="button" aria-pressed={isolated} disabled={!reviewPartCubes.length}
        onClick={() => setIsolatePart(!isolatePart)}>
        {isolated ? "显示整个房间" : "单看本步对象"}</button>
    </div>}
    {trace && !surface && <div className="trace-subject" aria-label="当前部件与搜索格">
      <strong>{targetLabel || trace.part_id}</strong>
      <span><i className="part-swatch"/>部件占据格{!isolated && " · 斜纹表示被遮挡"}</span>
      {visualization?.targets[0]?.depth !== undefined && <span><i className="cell-swatch"
        style={reviewTargets[0] && {borderColor: "#" + reviewStyle(reviewTargets[0]).edge.toString(16).padStart(6, "0")}}/>
        {visualization.targets[0].depth === 0 ? "D0 根格" : "D" + visualization.targets[0].depth + " 子格"}
        {" · 边长 " + metres(trace.tree.root_size_m / 2 ** visualization.targets[0].depth) + " m"}</span>}
      {visualization?.targets[0]?.depth === 0 && <small>根格包住整个部件，包含周围空域。</small>}
      {reviewTargets.some(t => t.traversal && t.worldPose && t.localBounds && (t.depth ?? 0) > 0) &&
        <small>浅灰线框标出当前格所属的父格。</small>}
      <button type="button" aria-pressed={isolated} disabled={!partCubes.length} onClick={() => setIsolatePart(!isolated)}>
        {isolated ? "显示整个房间" : "单看此部件"}</button>
    </div>}
    {unavailable && <p className="scene-error" role="status">三维视图需要浏览器支持 WebGL 2。</p>}

  </div>;
}
