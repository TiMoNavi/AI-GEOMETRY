import * as THREE from 'three';
import { OrbitControls } from '../shared/vendor/OrbitControls.js';
import { PLYLoader } from '../shared/vendor/PLYLoader.js';

const byId = id => document.getElementById(id);
const canvas = byId('scene');
const stage = byId('stage');
const status = byId('status');
const slider = byId('time');
const preview = byId('phone-frame');
const portraitPreview = byId('phone-frame-portrait');
const portraitContext = portraitPreview.getContext('2d');
const pixelSizeInput = byId('pixel-size');
const playButton = byId('play');
const recordButton = byId('record');
const sequenced = document.documentElement.classList.contains('sequence-active');
const scan = new URLSearchParams(location.search).get('scan') || 'office-2';
if (!/^[a-z0-9-]+$/.test(scan)) throw new Error('Invalid scan name');
const base = new URL('../.private/scan-replay/' + scan + '/', import.meta.url);
const CAPTURE_PLAY_SECONDS = 20;
const POST_STEP = 1.75;
const PIXEL_STEP = 3; // 20 s capture + 7 s results + 3 s voxel build = 30 s.
const PIXEL_START_SECONDS = CAPTURE_PLAY_SECONDS + POST_STEP * 4;
const TOTAL_PLAY_SECONDS = PIXEL_START_SECONDS + PIXEL_STEP;
const TSDF_OPACITY = 0.5;
const layer = {
  points: byId('layer-points'), voxels: byId('layer-voxels'),
  lidar: byId('layer-lidar'), tsdf: byId('layer-tsdf'),
  room: byId('layer-room'), pixels: byId('layer-pixels'), plane: byId('layer-camera-plane'),
};

const scene = new THREE.Scene();
scene.background = new THREE.Color('#0a0a0a');
const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, preserveDrawingBuffer: true });
renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.5));
renderer.outputColorSpace = THREE.SRGBColorSpace;
const camera = new THREE.OrthographicCamera(-4, 4, 3, -3, 0.03, 80);
const phoneCamera = new THREE.PerspectiveCamera(52, 4 / 3, 0.02, 80);
phoneCamera.matrixAutoUpdate = false;
const orbit = new OrbitControls(camera, canvas);
orbit.enableDamping = true;
orbit.dampingFactor = 0.08;
orbit.minZoom = 0.55;
orbit.maxZoom = 5;
orbit.maxPolarAngle = Math.PI / 2.02;
const grid = new THREE.GridHelper(8, 20, '#303030', '#222222');
grid.material.transparent = true;
grid.material.opacity = 0.7;
scene.add(grid);

const phoneMarker = new THREE.Group();
phoneMarker.matrixAutoUpdate = false;
scene.add(phoneMarker);
let cameraPlane, planeCanvas, planeContext, planeTexture;
let cloud, pointGeometry, pointTimes, pointPositions, pointColors, pathLine, metadata;
let roomGroup, lidarMesh, tsdfMesh, tsdfFirstSeen, currentVoxels, voxelTimes = [];
let pixelMesh, pixelHeights, pixelGuide, pixelSizeTimer;
const voxelCache = new Map();
let sceneSize = 4.8, sceneFloor = 0, sceneCeiling = 3;
let time = 0, playing = false, mode = 'overview', lastAnimation = 0, lastFrameIndex = -1;
let recorder = null, recordStream = null, recordCanvas = null, recordContext = null;
let recordedChunks = [];

function url(path) { return new URL(path, base); }
async function fetchChecked(path, type) {
  const response = await fetch(url(path), { cache: 'no-store' });
  if (!response.ok) throw new Error(path + ': HTTP ' + response.status);
  return type === 'json' ? response.json() : response.arrayBuffer();
}
function clamp01(value) { return Math.max(0, Math.min(1, value)); }
function upperBound(values, current) {
  let lo = 0, hi = values.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (values[mid] <= current) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}
function indexedTime(items, current) {
  let lo = 0, hi = items.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (items[mid].t <= current) lo = mid + 1;
    else hi = mid;
  }
  return Math.max(0, lo - 1);
}
function seconds(value) {
  return String(Math.floor(value / 60)).padStart(2, '0') + ':' +
    String(Math.floor(value % 60)).padStart(2, '0');
}
function drawPortraitFrame() {
  if (!preview.complete || !preview.naturalWidth) return;
  const rotation = Number(byId('frame-rotation').value);
  const side = rotation === 90 || rotation === -90;
  portraitPreview.width = side ? preview.naturalHeight : preview.naturalWidth;
  portraitPreview.height = side ? preview.naturalWidth : preview.naturalHeight;
  portraitPreview.style.aspectRatio = portraitPreview.width + ' / ' + portraitPreview.height;
  portraitContext.setTransform(1, 0, 0, 1, 0, 0);
  portraitContext.clearRect(0, 0, portraitPreview.width, portraitPreview.height);
  if (rotation === -90) portraitContext.translate(0, portraitPreview.height);
  else if (rotation === 90) portraitContext.translate(portraitPreview.width, 0);
  else if (rotation === 180) portraitContext.translate(portraitPreview.width, portraitPreview.height);
  portraitContext.rotate(rotation * Math.PI / 180);
  portraitContext.drawImage(preview, 0, 0);
  portraitContext.setTransform(1, 0, 0, 1, 0, 0);
}
function makeLines(segments, color, opacity = 1) {
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', new THREE.Float32BufferAttribute(segments, 3));
  return new THREE.LineSegments(geometry, new THREE.LineBasicMaterial({
    color, transparent: opacity < 1, opacity, depthWrite: false,
  }));
}
function frameCorners(k, distance) {
  const intrinsics = k || [540, 0, 0, 0, 540, 0, 320, 240, 1];
  return [[0, 0], [640, 0], [640, 480], [0, 480]].map(([u, v]) =>
    new THREE.Vector3((u - intrinsics[6]) * distance / intrinsics[0],
      -(v - intrinsics[7]) * distance / intrinsics[4], -distance));
}
function makePhone(intrinsics) {
  const corners = frameCorners(intrinsics, 0.54);
  const segments = [];
  for (let i = 0; i < 4; i++) {
    segments.push(0, 0, 0, ...corners[i].toArray());
    segments.push(...corners[i].toArray(), ...corners[(i + 1) % 4].toArray());
  }
  const frustum = makeLines(segments, '#f3b77d', 0.93);
  frustum.material.depthTest = false;
  phoneMarker.add(frustum);
  const body = new THREE.Mesh(new THREE.BoxGeometry(0.085, 0.155, 0.014),
    new THREE.MeshBasicMaterial({ color: '#e2b28b' }));
  // The AR camera's landscape sensor axes are rolled relative to the upright phone.
  body.rotation.z = Math.PI / 2;
  body.position.z = 0.024;
  phoneMarker.add(body);
  phoneMarker.userData = { frustum, body };

  const planeCorners = frameCorners(intrinsics, 0.55);
  const face = new THREE.BufferGeometry();
  face.setAttribute('position', new THREE.Float32BufferAttribute([
    ...planeCorners[0].toArray(), ...planeCorners[1].toArray(), ...planeCorners[2].toArray(),
    ...planeCorners[0].toArray(), ...planeCorners[2].toArray(), ...planeCorners[3].toArray(),
  ], 3));
  face.setAttribute('uv', new THREE.Float32BufferAttribute([0, 1, 1, 1, 1, 0, 0, 1, 1, 0, 0, 0], 2));
  face.computeVertexNormals();
  planeCanvas = document.createElement('canvas');
  planeCanvas.width = 640;
  planeCanvas.height = 480;
  planeContext = planeCanvas.getContext('2d');
  planeTexture = new THREE.CanvasTexture(planeCanvas);
  planeTexture.colorSpace = THREE.SRGBColorSpace;
  cameraPlane = new THREE.Mesh(face, new THREE.MeshBasicMaterial({
    map: planeTexture, side: THREE.DoubleSide, transparent: true, opacity: 0.72, depthWrite: false,
  }));
  cameraPlane.renderOrder = 6;
  phoneMarker.add(cameraPlane);
  preview.addEventListener('load', () => {
    planeContext.drawImage(preview, 0, 0, 640, 480);
    planeTexture.needsUpdate = true;
    drawPortraitFrame();
  });
  const k = intrinsics || [540, 0, 0, 0, 540, 0, 320, 240, 1];
  const near = phoneCamera.near, far = phoneCamera.far;
  phoneCamera.projectionMatrix.makePerspective(-k[6] * near / k[0],
    (640 - k[6]) * near / k[0], k[7] * near / k[4],
    -(480 - k[7]) * near / k[4], near, far);
  phoneCamera.projectionMatrixInverse.copy(phoneCamera.projectionMatrix).invert();
}
function makeRoomOutline(polygon) {
  if (!Array.isArray(polygon) || polygon.length < 3) return;
  const points = polygon.map(item => new THREE.Vector3(item[0], 0.014, item[1]));
  points.push(points[0].clone());
  scene.add(new THREE.Line(new THREE.BufferGeometry().setFromPoints(points),
    new THREE.LineBasicMaterial({ color: '#555555', transparent: true, opacity: 0.8 })));
}
function makeCloud(positions, colors, firstSeen) {
  if (positions.length !== colors.length || positions.length / 3 !== firstSeen.length)
    throw new Error('Point buffers have mismatched lengths');
  pointPositions = positions;
  pointColors = colors;
  pointTimes = firstSeen;
  pointGeometry = new THREE.BufferGeometry();
  pointGeometry.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3));
  pointGeometry.setAttribute('color', new THREE.Uint8BufferAttribute(colors, 3, true));
  pointGeometry.setAttribute('firstSeen', new THREE.Float32BufferAttribute(firstSeen, 1));
  pointGeometry.computeBoundingBox();
  pointGeometry.computeBoundingSphere();
  cloud = new THREE.Points(pointGeometry, new THREE.ShaderMaterial({
    uniforms: { uTime: { value: 0 }, uSize: { value: 24 }, uOpacity: { value: 1 } },
    vertexShader: [
      'attribute vec3 color; attribute float firstSeen;',
      'uniform float uTime; uniform float uSize;',
      'varying vec3 vColor; varying float vAge;',
      'void main(){',
      '  vColor=color; vAge=uTime-firstSeen;',
      '  vec4 eye=modelViewMatrix*vec4(position,1.0);',
      '  gl_Position=projectionMatrix*eye;',
      '  gl_PointSize=clamp(uSize/max(0.3,-eye.z),2.2,8.0);',
      '}',
    ].join('\n'),
    fragmentShader: [
      'uniform float uOpacity; varying vec3 vColor; varying float vAge;',
      'void main(){',
      '  if(vAge<0.0) discard;',
      '  float r=length(gl_PointCoord-vec2(0.5));',
      '  float a=exp(-r*r*15.0)*(0.2+0.8*smoothstep(0.0,0.5,vAge))*uOpacity;',
      '  if(a<0.025) discard;',
      '  float grey=dot(vColor,vec3(0.299,0.587,0.114));',
      '  gl_FragColor=vec4(mix(vec3(grey),vColor,0.78),a);',
      '}',
    ].join('\n'),
    transparent: true, depthWrite: false,
  }));
  cloud.frustumCulled = false;
  scene.add(cloud);
  const box = pointGeometry.boundingBox;
  const center = box.getCenter(new THREE.Vector3());
  const span = box.getSize(new THREE.Vector3());
  // An oblique view projects both horizontal spans and the wall height into
  // screen Y. Fit that silhouette, not just the larger floor dimension.
  sceneSize = Math.max(3.4, span.x + span.z, span.y * 1.6) * 1.05;
  sceneFloor = box.min.y;
  sceneCeiling = box.max.y;
  camera.position.copy(center).add(new THREE.Vector3(5.5, 5.4, 5.5));
  orbit.target.copy(center);
  camera.lookAt(center);
  orbit.update();
  grid.position.y = sceneFloor - 0.035;
}
function buildVoxelLayer(step) {
  const key = String(step);
  if (voxelCache.has(key)) return voxelCache.get(key);
  const occupied = new Map();
  for (let i = 0; i < pointTimes.length; i++) {
    const x = Math.floor(pointPositions[i * 3] / step);
    const y = Math.floor(pointPositions[i * 3 + 1] / step);
    const z = Math.floor(pointPositions[i * 3 + 2] / step);
    const cell = x + ',' + y + ',' + z;
    if (!occupied.has(cell)) occupied.set(cell, [x, y, z, pointTimes[i]]);
  }
  const times = new Float32Array(occupied.size);
  // One open surface patch per observed cell. Full wireframe cubes put twelve
  // triangles over every point and obscure the actual RGB-D observations.
  const segments = new Float32Array(occupied.size * 8 * 3);
  const radius = step * 0.47;
  let index = 0;
  for (const [x, y, z, first] of occupied.values()) {
    const neighborCount = [
      occupied.has((x - 1) + ',' + y + ',' + z) + occupied.has((x + 1) + ',' + y + ',' + z),
      occupied.has(x + ',' + (y - 1) + ',' + z) + occupied.has(x + ',' + (y + 1) + ',' + z),
      occupied.has(x + ',' + y + ',' + (z - 1)) + occupied.has(x + ',' + y + ',' + (z + 1)),
    ];
    const normal = neighborCount.indexOf(Math.min(...neighborCount));
    const center = [(x + 0.5) * step, (y + 0.5) * step, (z + 0.5) * step];
    const a = (normal + 1) % 3, b = (normal + 2) % 3;
    const corners = [[-1, -1], [1, -1], [1, 1], [-1, 1]].map(([u, v]) => {
      const point = center.slice();
      point[a] += u * radius; point[b] += v * radius;
      return point;
    });
    for (let edge = 0; edge < 4; edge++) {
      segments.set(corners[edge], index * 24 + edge * 6);
      segments.set(corners[(edge + 1) % 4], index * 24 + edge * 6 + 3);
    }
    times[index] = first;
    index++;
  }
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', new THREE.BufferAttribute(segments, 3));
  geometry.setDrawRange(0, 0);
  const mesh = new THREE.LineSegments(geometry, new THREE.LineBasicMaterial({
    color: '#9bb0ad', transparent: true, opacity: 0.10, depthWrite: false,
  }));
  mesh.frustumCulled = false;
  scene.add(mesh);
  const result = { mesh, times };
  voxelCache.set(key, result);
  return result;
}
function selectVoxels() {
  if (currentVoxels) currentVoxels.mesh.visible = false;
  currentVoxels = buildVoxelLayer(Number(byId('voxel-step').value));
  voxelTimes = currentVoxels.times;
  updateTime(time);
}
function buildPixelMesh(step) {
  const occupied = new Map();
  for (let i = 0; i < pointTimes.length; i++) {
    const px = pointPositions[i * 3], py = pointPositions[i * 3 + 1], pz = pointPositions[i * 3 + 2];
    if (!Number.isFinite(px + py + pz)) continue;
    const x = Math.floor(px / step), y = Math.floor(py / step), z = Math.floor(pz / step);
    const key = x + ',' + y + ',' + z;
    let cell = occupied.get(key);
    if (!cell) { cell = { x, y, z, r: 0, g: 0, b: 0, n: 0 }; occupied.set(key, cell); }
    cell.r += pointColors[i * 3]; cell.g += pointColors[i * 3 + 1]; cell.b += pointColors[i * 3 + 2];
    cell.n++;
  }
  const cells = [...occupied.values()].sort((a, b) => a.y - b.y || a.x - b.x || a.z - b.z);
  const geometry = new THREE.BoxGeometry(1, 1, 1);
  const shades = [0.82, 0.68, 1, 0.5, 0.91, 0.76];
  const faceColors = new Float32Array(24 * 3);
  for (let face = 0; face < 6; face++)
    for (let vertex = 0; vertex < 4; vertex++)
      faceColors.fill(shades[face], (face * 4 + vertex) * 3, (face * 4 + vertex + 1) * 3);
  geometry.setAttribute('color', new THREE.BufferAttribute(faceColors, 3));
  const mesh = new THREE.InstancedMesh(geometry,
    new THREE.MeshBasicMaterial({ color: '#ffffff', vertexColors: true }), cells.length);
  const matrix = new THREE.Matrix4(), color = new THREE.Color();
  const size = step * 0.94;
  const heights = new Float32Array(cells.length);
  for (let i = 0; i < cells.length; i++) {
    const cell = cells[i];
    const cy = (cell.y + 0.5) * step;
    matrix.makeScale(size, size, size);
    matrix.setPosition((cell.x + 0.5) * step, cy, (cell.z + 0.5) * step);
    mesh.setMatrixAt(i, matrix);
    color.setRGB(cell.r / cell.n / 255, cell.g / cell.n / 255, cell.b / cell.n / 255, THREE.SRGBColorSpace);
    mesh.setColorAt(i, color);
    heights[i] = cy;
  }
  mesh.instanceMatrix.needsUpdate = true;
  if (mesh.instanceColor) mesh.instanceColor.needsUpdate = true;
  mesh.count = 0;
  mesh.frustumCulled = false;
  if (pixelMesh) {
    scene.remove(pixelMesh);
    pixelMesh.dispose?.();
    pixelMesh.geometry.dispose();
    pixelMesh.material.dispose();
  }
  pixelMesh = mesh;
  pixelHeights = heights;
  scene.add(mesh);
  byId('pixel-count').textContent = cells.length.toLocaleString('zh-CN') + ' 个彩色表面方块 · 可继续调节';
}
function makePixelGuide() {
  const box = pointGeometry.boundingBox;
  const span = box.getSize(new THREE.Vector3());
  const shape = new THREE.EdgesGeometry(new THREE.BoxGeometry(span.x + 0.3, 0.012, span.z + 0.3));
  pixelGuide = new THREE.LineSegments(shape, new THREE.LineBasicMaterial({
    color: '#f3b77d', transparent: true, opacity: 0.4, depthWrite: false,
  }));
  pixelGuide.position.set((box.min.x + box.max.x) / 2, box.min.y, (box.min.z + box.max.z) / 2);
  pixelGuide.visible = false;
  scene.add(pixelGuide);
}
function selectPixelSize() {
  byId('pixel-size-label').textContent = pixelSizeInput.value + ' cm';
  clearTimeout(pixelSizeTimer);
  pixelSizeTimer = setTimeout(() => {
    if (!metadata) return;
    buildPixelMesh(Number(pixelSizeInput.value) / 100);
    updateTime(time);
  }, 80);
}
function makePath(poses) {
  const path = poses.map(item => new THREE.Vector3(item.pose[12], item.pose[13], item.pose[14]));
  pathLine = new THREE.Line(new THREE.BufferGeometry().setFromPoints(path),
    new THREE.LineBasicMaterial({ color: '#e4ad80', transparent: true, opacity: 0.8 }));
  pathLine.frustumCulled = false;
  scene.add(pathLine);
}
function makeRoomPlan(roomPlan) {
  roomGroup = new THREE.Group();
  if (!roomPlan) return;
  for (const wall of roomPlan.walls || []) {
    const [ax, az] = wall.a, [bx, bz] = wall.b, h = wall.height;
    const segments = [ax,0,az,bx,0,bz, ax,h,az,bx,h,bz,
      ax,0,az,ax,h,az, bx,0,bz,bx,h,bz];
    roomGroup.add(makeLines(segments, '#d4d4d4', 0.77));
  }
  for (const item of roomPlan.objects || []) {
    const size = item.size;
    const edges = new THREE.EdgesGeometry(new THREE.BoxGeometry(size[0], size[1], size[2]));
    const frame = new THREE.LineSegments(edges,
      new THREE.LineBasicMaterial({ color: '#9d9d9d', transparent: true, opacity: 0.78 }));
    frame.position.set(...item.center);
    frame.rotation.y = item.rotY || 0;
    roomGroup.add(frame);
  }
  scene.add(roomGroup);
}
async function loadFinalMesh(path, color, opacity, useVertexColors = false) {
  const buffer = await fetchChecked(path);
  const geometry = new PLYLoader().parse(buffer);
  if (useVertexColors && !geometry.getAttribute('color'))
    throw new Error('PLY 缺少顶点颜色');
  // Open3D PLYs store positions/normals as doubles; WebGL attributes use floats.
  for (const name of ['position', 'normal']) {
    const attribute = geometry.getAttribute(name);
    if (attribute?.array instanceof Float64Array)
      geometry.setAttribute(name, new THREE.Float32BufferAttribute(attribute.array, attribute.itemSize));
  }
  const mesh = new THREE.Mesh(geometry, new THREE.MeshBasicMaterial({
    color, side: useVertexColors ? THREE.FrontSide : THREE.DoubleSide,
    vertexColors: useVertexColors,
    transparent: opacity < 1, opacity,
    depthWrite: opacity >= 1 && useVertexColors, depthTest: true,
  }));
  mesh.frustumCulled = false;
  mesh.visible = false;
  scene.add(mesh);
  return mesh;
}
async function applyPhotoAtlas(mesh) {
  const assets = metadata.layerAssets;
  const [uvBuffer, maskBuffer, texture] = await Promise.all([
    fetchChecked(assets.tsdfUVs), fetchChecked(assets.tsdfPhotoMask),
    new THREE.TextureLoader().loadAsync(url(assets.tsdfAtlas).href),
  ]);
  const faces = (mesh.geometry.index?.count || mesh.geometry.attributes.position.count) / 3;
  const uv = new Float32Array(uvBuffer), mask = new Uint8Array(maskBuffer);
  if (uv.length !== faces * 6 || mask.length !== faces)
    throw new Error('照片贴图索引与 TSDF 面片数不匹配');
  const old = mesh.geometry;
  mesh.geometry = old.index ? old.toNonIndexed() : old;
  if (mesh.geometry !== old) old.dispose();
  mesh.geometry.setAttribute('uv', new THREE.Float32BufferAttribute(uv, 2));
  const colors = mesh.geometry.getAttribute('color');
  const white = colors.array instanceof Uint8Array ? 255 : 1;
  for (let face = 0; face < faces; face++) {
    if (!mask[face]) continue;
    colors.array.fill(white, face * 9, face * 9 + 9);
  }
  colors.needsUpdate = true;
  texture.colorSpace = THREE.SRGBColorSpace;
  texture.anisotropy = Math.min(8, renderer.capabilities.getMaxAnisotropy());
  mesh.material.map = texture;
  mesh.material.needsUpdate = true;
}
async function loadFinalLayers() {
  for (const [name, color, opacity] of [['tsdf', '#ffffff', TSDF_OPACITY], ['lidar', '#e1ab7e', 0.19]]) {
    const path = metadata.layerAssets?.[name];
    if (!path) { layer[name].checked = false; layer[name].disabled = true; continue; }
    try {
      const mesh = await loadFinalMesh(path, color, opacity, name === 'tsdf');
      if (name === 'lidar') lidarMesh = mesh;
      else {
        if (metadata.layerAssets?.tsdfAtlas) {
          try { await applyPhotoAtlas(mesh); }
          catch (error) {
            console.warn('照片贴图不可用，回退到彩色顶点：', error);
            status.textContent = '照片贴图不可用，改用彩色顶点：' + error.message;
          }
        }
        if (metadata.layerAssets?.tsdfFirstSeen) {
          tsdfFirstSeen = new Float32Array(await fetchChecked(metadata.layerAssets.tsdfFirstSeen));
          const faces = (mesh.geometry.index?.count || mesh.geometry.attributes.position.count) / 3;
          if (tsdfFirstSeen.length !== faces) throw new Error('TSDF 时间索引与网格面数不匹配');
        }
        tsdfMesh = mesh;
      }
      updateTime(time);
    } catch (error) {
      layer[name].checked = false;
      layer[name].disabled = true;
      status.textContent = name.toUpperCase() + ' 图层读取失败：' + error.message;
    }
  }
}
function poseAt(current) {
  const poses = metadata.poses;
  const index = indexedTime(poses, current);
  const a = poses[index];
  if (index === poses.length - 1 || poses[index + 1].t <= a.t) return new THREE.Matrix4().fromArray(a.pose);
  const b = poses[index + 1];
  const fraction = clamp01((current - a.t) / (b.t - a.t));
  const ma = new THREE.Matrix4().fromArray(a.pose), mb = new THREE.Matrix4().fromArray(b.pose);
  const pa = new THREE.Vector3(), pb = new THREE.Vector3();
  const qa = new THREE.Quaternion(), qb = new THREE.Quaternion();
  const sa = new THREE.Vector3(), sb = new THREE.Vector3();
  ma.decompose(pa, qa, sa);
  mb.decompose(pb, qb, sb);
  return new THREE.Matrix4().compose(pa.lerp(pb, fraction), qa.slerp(qb, fraction), sa);
}
function chapterAt(current) {
  const elapsed = current - CAPTURE_PLAY_SECONDS;
  if (elapsed < 0) return { id: 'scan', index: 0, progress: current / CAPTURE_PLAY_SECONDS,
    title: '扫描中', subtitle: '真实采集 · 加速回放', note: '彩色 TSDF 终态网格按已扫表面首见时间逐块显现。' };
  if (current >= PIXEL_START_SECONDS) return { id: 'pixels', index: 5,
    progress: clamp01((current - PIXEL_START_SECONDS) / PIXEL_STEP),
    title: '体素堆叠', subtitle: '表面量化 · 自下而上',
    note: '已观测 RGB-D 表面点按空间格聚合成彩色方块；完成后可调节体素尺寸。' };
  const stages = [
    ['filter', '表面收束', '导出结果演示 1/4', '未被镜头直接观测到的少量终态面片逐步补入。'],
    ['lidar', 'LiDAR 网格', '后处理演示 2/4', '终态 PLY 的抽稀预览；显现动画不代表实时网格时间戳。'],
    ['fusion', '彩色网格全貌', '导出结果演示 3/4', '彩色 TSDF 已随扫描显现，此处展示它的完整终态。'],
    ['structure', '结构叠加', '后处理演示 4/4', 'RoomPlan 墙体与家具框是语义推断，和观测表面分层显示。'],
  ];
  const index = Math.min(3, Math.floor(elapsed / POST_STEP));
  const stage = stages[index];
  return { id: stage[0], index: index + 1,
    progress: clamp01((elapsed - index * POST_STEP) / POST_STEP),
    title: stage[1], subtitle: stage[2], note: stage[3] };
}
function reveal(mesh, amount) {
  if (!mesh) return;
  const total = mesh.geometry.index?.count || mesh.geometry.attributes.position.count;
  mesh.geometry.setDrawRange(0, Math.floor(total * clamp01(amount) / 3) * 3);
}
function updateTime(next, forceTeaserLayers = false) {
  if (!metadata) return;
  const total = TOTAL_PLAY_SECONDS;
  time = Math.max(0, Math.min(total, next));
  const captureTime = Math.min(time / CAPTURE_PLAY_SECONDS * metadata.duration, metadata.duration);
  const chapter = chapterAt(time);
  const pixelProgress = clamp01((time - PIXEL_START_SECONDS) / PIXEL_STEP);
  const pixelActive = chapter.id === 'pixels' && (layer.pixels.checked || forceTeaserLayers) && !!pixelMesh;
  const pixelFade = pixelActive ? clamp01(pixelProgress * 2.2) : 0;
  if (!sequenced) {
    slider.value = String(time);
    byId('time-label').value = seconds(time) + ' / ' + seconds(total);
  }
  byId('stage-name').textContent = chapter.title;
  byId('stage-step').textContent = chapter.subtitle;
  byId('layer-note').textContent = chapter.note;
  byId('progress').textContent = Math.round(100 * chapter.progress) + '%';
  document.querySelectorAll('[data-chapter]').forEach((node, index) => {
    node.classList.toggle('current', index === chapter.index);
    node.classList.toggle('complete', index < chapter.index);
  });
  const count = upperBound(pointTimes, captureTime + 0.0001);
  pointGeometry.setDrawRange(0, count);
  cloud.material.uniforms.uTime.value = captureTime;
  const pointOpacity = chapter.id === 'fusion' || chapter.id === 'structure' ? 0.15 :
    layer.tsdf.checked && tsdfFirstSeen ? 0.24 : 0.96;
  cloud.material.uniforms.uOpacity.value = (mode === 'phone' ? pointOpacity * 0.5 : pointOpacity) * (1 - pixelFade);
  cloud.visible = (layer.points.checked || forceTeaserLayers) && pixelFade < 0.995;
  byId('point-count').textContent = count.toLocaleString('zh-CN') + ' / ' + metadata.pointCount.toLocaleString('zh-CN');
  if (currentVoxels) {
    currentVoxels.mesh.geometry.setDrawRange(0, upperBound(voxelTimes, captureTime + 0.0001) * 8);
    currentVoxels.mesh.visible = layer.voxels.checked && !pixelActive;
  }
  const frameIndex = indexedTime(metadata.frames, captureTime);
  byId('frame-count').textContent = (frameIndex + 1) + ' / ' + metadata.frameCount;
  if (frameIndex !== lastFrameIndex) {
    lastFrameIndex = frameIndex;
    if (metadata.frames[frameIndex].rgb) preview.src = url(metadata.frames[frameIndex].rgb).href;
  }
  const poseIndex = indexedTime(metadata.poses, captureTime);
  pathLine.geometry.setDrawRange(0, poseIndex + 1);
  const pose = poseAt(captureTime);
  phoneMarker.matrix.copy(pose);
  phoneMarker.updateMatrixWorld(true);
  phoneCamera.matrix.copy(pose);
  phoneCamera.updateMatrixWorld(true);
  if (cameraPlane) {
    cameraPlane.visible = layer.plane.checked && !pixelActive;
    cameraPlane.material.opacity = mode === 'phone' ? 0.88 :
      time < CAPTURE_PLAY_SECONDS ? 0.72 : 0.20;
  }

  const post = time - CAPTURE_PLAY_SECONDS;
  phoneMarker.visible = !pixelActive;
  if (pathLine) pathLine.visible = !pixelActive;
  if (lidarMesh) {
    const amount = (post - POST_STEP) / POST_STEP;
    reveal(lidarMesh, amount);
    lidarMesh.visible = layer.lidar.checked && amount > 0 && !pixelActive;
  }
  if (tsdfMesh) {
    const totalFaces = (tsdfMesh.geometry.index?.count || tsdfMesh.geometry.attributes.position.count) / 3;
    const seenFaces = tsdfFirstSeen ? upperBound(tsdfFirstSeen, captureTime + 0.0001) : 0;
    const finalFaces = seenFaces + Math.floor((totalFaces - seenFaces) * clamp01(post / POST_STEP));
    tsdfMesh.geometry.setDrawRange(0, finalFaces * 3);
    tsdfMesh.material.opacity = TSDF_OPACITY * (1 - pixelFade);
    tsdfMesh.visible = (layer.tsdf.checked || forceTeaserLayers) && finalFaces > 0 && pixelFade < 0.995;
  }
  if (roomGroup) {
    const amount = clamp01((post - POST_STEP * 3) / POST_STEP);
    roomGroup.visible = (layer.room.checked || forceTeaserLayers) && amount > 0 && !pixelActive;
    roomGroup.children.forEach((child, index) => {
      child.visible = index < Math.ceil(roomGroup.children.length * amount);
    });
  }
  if (pixelMesh) {
    const box = pointGeometry.boundingBox;
    const height = box.max.y - box.min.y;
    pixelMesh.count = pixelActive ? pixelProgress >= 1 ? pixelHeights.length :
      pixelProgress > 0 ? upperBound(pixelHeights, box.min.y + height * pixelProgress) : 0 : 0;
    pixelMesh.visible = pixelActive && pixelMesh.count > 0;
    pixelGuide.visible = pixelActive && pixelProgress > 0 && pixelProgress < 1;
    pixelGuide.position.y = box.min.y + height * pixelProgress;
  }
  pixelSizeInput.disabled = time < total - 0.001 || !layer.pixels.checked;
  const visibleLayers = [cloud.visible && count > 0,
    currentVoxels?.mesh.visible && currentVoxels.mesh.geometry.drawRange.count > 0,
    lidarMesh?.visible, tsdfMesh?.visible, roomGroup?.visible, pixelMesh?.visible].filter(Boolean).length;
  byId('layer-status').textContent = visibleLayers + ' / 6 已显示';
  for (const [name, available] of [['lidar', post > POST_STEP],
    ['tsdf', !!tsdfMesh && tsdfMesh.geometry.drawRange.count > 0],
    ['room', post > POST_STEP * 3], ['pixels', time >= PIXEL_START_SECONDS]]) {
    layer[name].closest('.layer-item').classList.toggle('pending', !available);
  }
}
// Both the opening preview and the scan use this same room scene, TSDF mesh,
// RGB-D points, and derived pixel mesh. No second room model is downloaded.
function seekTeaser(seconds) {
  if (!metadata) return;
  const local = Math.max(0, Math.min(8, seconds));
  stage.classList.add('teaser-mode');
  const mapped = local < 2 ? PIXEL_START_SECONDS - 0.05 :
    local < 7 ? PIXEL_START_SECONDS + (local - 2) * PIXEL_STEP / 5 : TOTAL_PLAY_SECONDS;
  updateTime(mapped, true);
  if (tsdfMesh) cloud.visible = false;
  if (currentVoxels) currentVoxels.mesh.visible = false;
  if (lidarMesh) lidarMesh.visible = false;
  phoneMarker.visible = false;
  if (pathLine) pathLine.visible = false;
  if (cameraPlane) cameraPlane.visible = false;
  grid.visible = false;
}
function seekScan(seconds) {
  if (!metadata) return;
  stage.classList.remove('teaser-mode');
  grid.visible = mode !== 'phone';
  updateTime(seconds);
}
function setMode(next) {
  if (!cameraPlane) return;
  mode = next;
  stage.classList.toggle('phone-mode', next === 'phone');
  grid.visible = next !== 'phone';
  if (pathLine) pathLine.visible = next !== 'phone';
  phoneMarker.userData.frustum.visible = next !== 'phone';
  phoneMarker.userData.body.visible = next !== 'phone';
  cameraPlane.renderOrder = next === 'phone' ? -2 : 6;
  orbit.enabled = next !== 'phone';
  for (const [name, id] of [['overview', 'overview']]) {
    const button = byId(id);
    button.classList.toggle('active', next === name);
    button.setAttribute('aria-pressed', String(next === name));
  }
  updateTime(time);
}
function setPlaying(next) {
  playing = next;
  playButton.textContent = next ? '❚❚ 暂停' : '▶ 播放';
}
function resize() {
  const width = stage.clientWidth, height = stage.clientHeight;
  if (width < 2 || height < 2) return;
  renderer.setSize(width, height, false);
  const aspect = width / height;
  camera.left = -sceneSize * aspect / 2;
  camera.right = sceneSize * aspect / 2;
  camera.top = sceneSize / 2;
  camera.bottom = -sceneSize / 2;
  camera.updateProjectionMatrix();
}
new ResizeObserver(resize).observe(stage);
function renderScene() {
  renderer.setScissorTest(false);
  renderer.setViewport(0, 0, stage.clientWidth, stage.clientHeight);
  if (mode !== 'phone') {
    orbit.update();
    renderer.render(scene, camera);
    return;
  }
  renderer.clear();
  const width = Math.min(stage.clientWidth, stage.clientHeight * 4 / 3);
  const left = (stage.clientWidth - width) / 2;
  renderer.setViewport(left, 0, width, stage.clientHeight);
  renderer.setScissor(left, 0, width, stage.clientHeight);
  renderer.setScissorTest(true);
  renderer.render(scene, phoneCamera);
  renderer.setScissorTest(false);
}
function paintRecording() {
  if (!recordContext) return;
  const w = recordCanvas.width, h = recordCanvas.height;
  recordContext.fillStyle = '#0a0a0a';
  recordContext.fillRect(0, 0, w, h);
  recordContext.drawImage(canvas, 0, 0, w, h);
  recordContext.fillStyle = '#0a0a0ace';
  recordContext.fillRect(0, 0, w, 60);
  recordContext.fillStyle = '#f1f1f1';
  recordContext.font = '24px sans-serif';
  recordContext.fillText('ANGRID  /  ' + byId('stage-name').textContent, 28, 39);
  recordContext.font = '15px sans-serif';
  recordContext.fillText(byId('time-label').value, w - 190, 37);
  const insetW = 180, insetH = 240, x = w - insetW - 28, y = h - insetH - 42;
  recordContext.fillStyle = '#0a0a0a';
  recordContext.fillRect(x - 4, y - 28, insetW + 8, insetH + 32);
  if (preview.complete && preview.naturalWidth) recordContext.drawImage(portraitPreview, x, y, insetW, insetH);
  recordContext.fillStyle = '#e5e5e5';
  recordContext.font = '14px sans-serif';
  recordContext.fillText('手机相机 / 竖屏同步帧', x + 4, y - 9);
}
function stopRecording() {
  if (recorder && recorder.state !== 'inactive') recorder.stop();
  recordButton.textContent = '录制 WebM';
  recordButton.classList.remove('active');
  recordContext = null;
}
function startRecording() {
  if (!metadata || !window.MediaRecorder || !HTMLCanvasElement.prototype.captureStream) {
    status.textContent = '此浏览器不支持画布录制，请使用屏幕录制。';
    return;
  }
  const mime = ['video/webm;codecs=vp9', 'video/webm;codecs=vp8', 'video/webm']
    .find(type => MediaRecorder.isTypeSupported(type));
  if (!mime) { status.textContent = '此浏览器不支持 WebM 录制。'; return; }
  setMode('overview');
  updateTime(0);
  recordCanvas = document.createElement('canvas');
  recordCanvas.width = 1280;
  recordCanvas.height = 720;
  recordContext = recordCanvas.getContext('2d');
  recordStream = recordCanvas.captureStream(30);
  recordedChunks = [];
  recorder = new MediaRecorder(recordStream, { mimeType: mime, videoBitsPerSecond: 8000000 });
  recorder.ondataavailable = event => { if (event.data.size) recordedChunks.push(event.data); };
  recorder.onstop = () => {
    const blob = new Blob(recordedChunks, { type: mime });
    const download = document.createElement('a');
    download.href = URL.createObjectURL(blob);
    download.download = 'scan-layers-' + scan + '.webm';
    download.click();
    setTimeout(() => URL.revokeObjectURL(download.href), 60000);
    recordStream.getTracks().forEach(track => track.stop());
    recordStream = null;
    recorder = null;
    status.textContent = '分层回放视频已保存到浏览器下载目录。';
  };
  recorder.start(1000);
  recordButton.textContent = '停止并保存';
  recordButton.classList.add('active');
  setPlaying(true);
}
function animate(now) {
  requestAnimationFrame(animate);
  if (sequenced && (document.documentElement.dataset.sequence === 'iphone' || !window.replayViewer)) {
    lastAnimation = now;
    return; // Pause the room renderer while the iPhone scene is visible.
  }
  const delta = Math.min(0.1, (now - lastAnimation) / 1000 || 0);
  lastAnimation = now;
  if (!metadata) return;
  if (playing) {
    updateTime(time + delta * Number(byId('speed').value));
    if (time >= TOTAL_PLAY_SECONDS) {
      setPlaying(false);
      if (recorder) stopRecording();
    }
  }
  renderScene();
  paintRecording();
}
requestAnimationFrame(animate);

byId('overview').addEventListener('click', () => setMode('overview'));
if (!sequenced) {
  playButton.addEventListener('click', () => {
    if (!metadata) return;
    if (time >= TOTAL_PLAY_SECONDS) updateTime(0);
    setPlaying(!playing);
  });
  byId('step-back').addEventListener('click', () => { setPlaying(false); updateTime(0); });
  slider.addEventListener('input', () => updateTime(Number(slider.value)));
  recordButton.addEventListener('click', () => recorder ? stopRecording() : startRecording());
}
Object.values(layer).forEach(input => input.addEventListener('change', () => updateTime(time)));
byId('voxel-step').addEventListener('change', selectVoxels);
pixelSizeInput.addEventListener('input', selectPixelSize);
byId('frame-rotation').addEventListener('change', drawPortraitFrame);
const importDrop = byId('import-drop');
const importInput = byId('import-zip');
async function importZip(file) {
  if (!file) return;
  if (!/\.zip$/i.test(file.name) || !file.size || file.size > 512 * 1024 * 1024) {
    status.textContent = '请选择不超过 512 MB 的单房间扫描 ZIP。';
    return;
  }
  setPlaying(false);
  importDrop.classList.add('busy');
  status.textContent = '正在导入 ' + file.name + '；预处理完成后自动打开回放…';
  try {
    const response = await fetch('/api/import', {
      method: 'POST', headers: { 'Content-Type': 'application/zip' }, body: file,
    });
    const result = await response.json().catch(() => null);
    if (!response.ok) throw new Error(result?.error ||
      '请用 replay_server.py 启动本地演示，才能在页面里上传 ZIP。');
    location.href = result.url;
  } catch (error) {
    status.textContent = '导入失败：' + error.message;
    importDrop.classList.remove('busy');
  }
}
importInput.addEventListener('change', () => importZip(importInput.files?.[0]));
importDrop.addEventListener('dragover', event => {
  event.preventDefault(); importDrop.classList.add('dragging');
});
importDrop.addEventListener('dragleave', () => importDrop.classList.remove('dragging'));
importDrop.addEventListener('drop', event => {
  event.preventDefault(); importDrop.classList.remove('dragging');
  importZip(event.dataTransfer?.files?.[0]);
});

async function main() {
  metadata = await fetchChecked('replay.json', 'json');
  const selectedLayers = new URLSearchParams(location.search).get('layers');
  if (selectedLayers !== null) {
    const selected = new Set(selectedLayers.split(','));
    for (const name of ['points', 'voxels', 'lidar', 'tsdf', 'room', 'pixels'])
      layer[name].checked = selected.has(name);
  }
  const [positionsBuffer, colorsBuffer, timesBuffer] = await Promise.all([
    fetchChecked(metadata.points.positions), fetchChecked(metadata.points.colors),
    fetchChecked(metadata.points.firstSeen),
  ]);
  if (!metadata.frames.length || !metadata.poses.length) throw new Error('The replay has no camera poses');
  makeCloud(new Float32Array(positionsBuffer), new Uint8Array(colorsBuffer), new Float32Array(timesBuffer));
  makePhone(metadata.frames[0].rgbIntrinsics);
  makePath(metadata.poses);
  makeRoomOutline(metadata.roomPolygon);
  makeRoomPlan(metadata.roomPlan);
  if (!metadata.roomPlan) { layer.room.checked = false; layer.room.disabled = true; }
  currentVoxels = buildVoxelLayer(Number(byId('voxel-step').value));
  voxelTimes = currentVoxels.times;
  makePixelGuide();
  buildPixelMesh(Number(pixelSizeInput.value) / 100);
  if (!sequenced) slider.max = String(TOTAL_PLAY_SECONDS);
  byId('speed').value = '1';
  resize();
  const requestedTime = Number(new URLSearchParams(location.search).get('t') || 0);
  updateTime(!sequenced && Number.isFinite(requestedTime) ? requestedTime : 0);
  status.textContent = metadata.frameCount + ' 组 RGB-D，' + metadata.poses.length +
    ' 个位姿，' + metadata.pointCount.toLocaleString('zh-CN') + ' 个彩色表面点。';
  await loadFinalLayers();
  window.replayViewer = { seekTeaser, seekScan, scanDuration: TOTAL_PLAY_SECONDS };
  window.dispatchEvent(new Event('scan-replay-ready'));
  if (!sequenced && new URLSearchParams(location.search).get('autoplay') === '1') setPlaying(true);
}
main().catch(error => {
  status.textContent = '读取失败：' + error.message + '。请先运行 prepare_replay.py。';
  window.dispatchEvent(new CustomEvent('scan-replay-error', { detail: error.message }));
  console.error(error);
});
