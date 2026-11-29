import * as THREE from 'three';
import { SVGRenderer } from 'three/addons/renderers/SVGRenderer.js';
import { boxCorners, fitProjection, segment } from '../../.agents/skills/anatomy/kit/iso-kit.mjs';

// Anatomy projects the same three bisecting planes onto the reference figure.
const projection = fitProjection(boxCorners({ x: -1, y: -1, w: 2, d: 2 }, -1, 1), 84, 76, { pad: 5 });
const gridPaths = [];
for (let a = -1; a <= 1; a++) {
  for (const face of [-1, 1]) {
    gridPaths.push(segment([a,-1,face], [a,1,face], projection), segment([-1,a,face], [1,a,face], projection), segment([face,a,-1], [face,a,1], projection));
  }
}
document.querySelector('#axis-map').innerHTML = '<path fill="none" stroke="#64857b" stroke-width="1.1" d="' + gridPaths.join(' ') + '"/>';

const renderer = new SVGRenderer();
renderer.setSize(700, 492);
renderer.setPrecision(2);
renderer.setClearColor(new THREE.Color(0xf5f2e9));
document.querySelector('#model').append(renderer.domElement);
const scene = new THREE.Scene();
const camera = new THREE.OrthographicCamera(-4.55, 4.55, 3.20, -3.20, 0.1, 60);
const root = new THREE.Group();
scene.add(root);
scene.add(new THREE.AmbientLight(0xffffff, 1.65));
const sun = new THREE.DirectionalLight(0xfff6df, 2.05);
sun.position.set(-3, 7, 5);
scene.add(sun);
const jade = new THREE.MeshLambertMaterial({ color: 0x579880 });
const amber = new THREE.MeshLambertMaterial({ color: 0xda8753 });
const levels = [0, 1, 2].map(level => {
  const count = 2 ** level;
  const group = new THREE.Group();
  const geometry = new THREE.BoxGeometry(2.4/count, 2.4/count, 2.4/count);
  for (let x = 0; x < count; x++) for (let y = 0; y < count; y++) for (let z = 0; z < count; z++) {
    const mesh = new THREE.Mesh(geometry, level && x >= count/2 && y >= count/2 && z >= count/2 ? amber : jade);
    mesh.userData.cell = [x,y,z];
    group.add(mesh);
  }
  root.add(group);
  return group;
});
const captions = ['从一个立方体开始，记录它占据的空间。','第一次细分，得到八个等大的子块。','再将每个子块一分为八，两层共有六十四个叶节点。'];
const levelLabel = document.querySelector('#level');
const leaves = document.querySelector('#leaves');
const caption = document.querySelector('#caption');
const index = document.querySelector('#index');
function ease(t) { const x = Math.max(0, Math.min(1,t)); return x*x*(3-2*x); }
window.drawFrame = function drawFrame(t) {
  const level = t < 2.1 ? 0 : t < 5.3 ? 1 : 2;
  levels.forEach((group,i) => { group.visible = i === level; });
  const count = 2 ** level;
  const firstGap = 0.58 * ease((t-2.1)/1.35);
  const secondGap = 0.25 * ease((t-5.3)/1.35);
  for (const mesh of levels[level].children) {
    const position = mesh.userData.cell.map(i => {
      const center = (i + 0.5 - count/2) * 2.4/count;
      const parentOffset = level ? (i < count/2 ? -0.5 : 0.5)*firstGap : 0;
      return center + parentOffset + (level === 2 ? ((i%2)-0.5)*secondGap : 0);
    });
    mesh.position.set(...position);
  }
  const angle = 0.68 + 0.32*ease(t/9);
  camera.position.set(9*Math.sin(angle),6.0,9*Math.cos(angle));
  camera.lookAt(0,0,0);
  levelLabel.textContent = String(level);
  leaves.textContent = String(levels[level].children.length);
  caption.textContent = captions[level];
  index.textContent = 'L' + level;
  renderer.render(scene,camera);
};
window.addEventListener('hf-seek', e => { if (Number.isFinite(e.detail?.time)) window.drawFrame(e.detail.time); });
window.drawFrame(0);
