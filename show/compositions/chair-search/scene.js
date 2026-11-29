import * as THREE from 'three';
import { createRoom } from './room.js';

const viewport = { w: 1390, h: 856 };
const renderer = new THREE.WebGLRenderer({ alpha: true, antialias: true, preserveDrawingBuffer: true, powerPreference:'high-performance' });
renderer.setSize(viewport.w, viewport.h, false);
renderer.setClearColor(0, 0);
renderer.outputColorSpace = THREE.SRGBColorSpace;
const host = document.querySelector('#world');
host.append(renderer.domElement);
const scene = new THREE.Scene();
const camera = new THREE.OrthographicCamera(-8,8,5,-5,0.1,70);
scene.add(new THREE.HemisphereLight(0xf5eee0,0x607578,1.70));
const sun = new THREE.DirectionalLight(0xffe6c6,2.30);
sun.position.set(3,10,6); scene.add(sun);
const rim = new THREE.DirectionalLight(0xa4d7e8,1.42);
rim.position.set(-4,5,-3); scene.add(rim);
const room = createRoom(); scene.add(room.group); room.group.updateMatrixWorld(true);
const surroundings = room.group.children.filter(part => part !== room.chair);
const furnitureMaterials = new Map();
for (const part of surroundings) part.traverse(obj=>{
  if (obj.isMesh) {
    if (!furnitureMaterials.has(obj.material)) {
      const m=obj.material.clone(); m.transparent=true; furnitureMaterials.set(obj.material,m);
    }
    obj.material=furnitureMaterials.get(obj.material);
  } else if (obj.isLineSegments) obj.userData.baseOpacity=obj.material.opacity;
});
const traces=[];
for (const part of surroundings) part.traverse(o=>{if(o.isLineSegments) traces.push(o);});
// Derive occupied surface cells from the actual mesh triangles, retaining their material colours.
function surfaceCells(group, pitch){
  const cells=new Map(),a=new THREE.Vector3(),b=new THREE.Vector3(),c=new THREE.Vector3(),p=new THREE.Vector3();
  group.traverse(mesh=>{
    if (!mesh.isMesh) return;
    const attr=mesh.geometry.getAttribute('position'),idx=mesh.geometry.getIndex();
    const count=idx?.count ?? attr.count;
    const vertex=(v,i)=>v.fromBufferAttribute(attr,idx ? idx.getX(i) : i).applyMatrix4(mesh.matrixWorld);
    for(let k=0;k<count;k+=3){
      vertex(a,k);vertex(b,k+1);vertex(c,k+2);
      const n=Math.max(1,Math.ceil(Math.max(a.distanceTo(b),b.distanceTo(c),c.distanceTo(a))/(pitch*.68)));
      for(let i=0;i<=n;i++) for(let j=0;j<=n-i;j++){
        const u=i/n,v=j/n;p.copy(a).multiplyScalar(1-u-v).addScaledVector(b,u).addScaledVector(c,v);
        if(p.y < -.025 || p.y>3.8 || p.x<0 || p.z<0 || p.x>=8 || p.z>=8) continue;
        const x=Math.floor(p.x/pitch),y=Math.max(0,Math.floor(p.y/pitch)),z=Math.floor(p.z/pitch), key=x+':'+y+':'+z;
        cells.set(key,{x:(x+.5)*pitch,y:(y+.5)*pitch,z:(z+.5)*pitch,color:mesh.material.color});
      }
    }
  });
  return [...cells.values()];
}
const pitch=.25, cells=surfaceCells(room.group,pitch);
const cubeMat=new THREE.MeshLambertMaterial({transparent:true,depthWrite:false});
const cubes=new THREE.InstancedMesh(new THREE.BoxGeometry(pitch*.78,pitch*.78,pitch*.78),cubeMat,cells.length);
const transform=new THREE.Matrix4(), rgb=new THREE.Color();
cells.forEach((p,i)=>{ cubes.setMatrixAt(i,transform.makeTranslation(p.x,p.y,p.z)); cubes.setColorAt(i,rgb.copy(p.color).lerp(new THREE.Color(0x9db5b4),.24)); });
scene.add(cubes);
const dotGeometry=new THREE.BufferGeometry();dotGeometry.setAttribute('position',new THREE.Float32BufferAttribute(cells.flatMap(c=>[c.x,c.y,c.z]),3));
const dots=new THREE.Points(dotGeometry,new THREE.PointsMaterial({color:0xaad7d1,size:2.6,sizeAttenuation:false,transparent:true,depthWrite:false}));scene.add(dots);
function lines(points,color,opacity=1,overlay=false){
  const geometry=new THREE.BufferGeometry();geometry.setAttribute('position',new THREE.Float32BufferAttribute(points.flat(2),3));
  return new THREE.LineSegments(geometry,new THREE.LineBasicMaterial({color,transparent:true,opacity,depthWrite:false,depthTest:!overlay}));
}
const ground=[];
for(let i=-4;i<=12;i+=.5){ground.push([[i,-.12,-4],[i,-.12,12]],[[-4,-.12,i],[12,-.12,i]]);}
const groundGrid=lines(ground,0x738a84,.17);scene.add(groundGrid);
function drawAxisLabels(){
  const coords=[];
  for(let i=0;i<=8;i+=.25){const length=i%1===0?.16:.065;coords.push([[i,-.09,8.27],[i,-.09,8.27+length]],[[8.27,-.09,i],[8.27+length,-.09,i]]);}
  coords.push([[0,-.09,8.27],[8,-.09,8.27]],[[8.27,-.09,0],[8.27,-.09,8]],[[0,0,8.27],[0,3.1,8.27]]);
  const axes=lines(coords,0xb1bcb2,.6);scene.add(axes);
  for(const [label,x,y,z] of [['X',8.12,0,8.55],['Z',8.53,0,-.1],['Y',0,3.32,8.27]]){
    const canvas=document.createElement('canvas'); canvas.width=64;canvas.height=64;
    const ctx=canvas.getContext('2d');ctx.fillStyle='#b8c5bd';ctx.font='40px monospace';ctx.textAlign='center';ctx.textBaseline='middle';ctx.fillText(label,32,32);
    const sprite=new THREE.Sprite(new THREE.SpriteMaterial({map:new THREE.CanvasTexture(canvas),transparent:true,depthTest:false,depthWrite:false}));sprite.scale.setScalar(.34);sprite.position.set(x,y,z);axes.add(sprite);
  }return axes;
}
const axes=drawAxisLabels();
const unitEdges=[];
for(let i=0;i<2;i++)for(let j=0;j<2;j++)unitEdges.push([[0,i,j],[1,i,j]],[[i,0,j],[i,1,j]],[[i,j,0],[i,j,1]]);
const floorEdges=unitEdges.filter(([a,b])=>a[1]===0&&b[1]===0);
const cellsByLevel=[0,1,2,3].map(level=>{
  const side=8/(2**level);const index=room.target.toArray().map(a=>Math.floor(a/side));
  const origin = new THREE.Vector3(...index.map(i=>i*side));
  return {side,index,origin};
});
function makeCellVolume(level){
  const model=cellsByLevel[level], shell=new THREE.Group();shell.position.copy(model.origin);shell.scale.setScalar(model.side);scene.add(shell);
  const edges=level===0?floorEdges:unitEdges;
  const frame=lines(edges,0xedbb87,1,true);frame.renderOrder=10;shell.add(frame);
  const braceMaterial=new THREE.MeshBasicMaterial({color:0xffc591,depthTest:false,depthWrite:false,transparent:true});
  const braces=new THREE.Group();shell.add(braces);
  const up=new THREE.Vector3(0,1,0);
  for(const [a,b] of edges){const from=new THREE.Vector3(...a),to=new THREE.Vector3(...b);const axis=to.clone().sub(from);const length=.095;const geo=new THREE.CylinderGeometry(.003,.003,length,5);
    for(const side of [0,1]){const bar=new THREE.Mesh(geo,braceMaterial);bar.position.copy(from).addScaledVector(axis,side?1-length/2:length/2);bar.quaternion.setFromUnitVectors(up,axis);bar.renderOrder=11;braces.add(bar);}}
  const divisions=[];
  for(const face of [0,1]) divisions.push([[.5,face,0],[.5,face,1]],[[0,face,.5],[1,face,.5]],[[face,0,.5],[face,1,.5]],[[.5,0,face],[.5,1,face]],[[0,.5,face],[1,.5,face]],[[face,.5,0],[face,.5,1]]);
  const guides=lines(level===0?[[[.5,0,0],[.5,0,1]],[[0,0,.5],[1,0,.5]]]:divisions,0xaccac3,0,true);guides.renderOrder=8;shell.add(guides);
  return {shell,frame,braceMaterial,guides};
}
const volumes=cellsByLevel.map((_,i)=>makeCellVolume(i));
const marker=new THREE.Mesh(new THREE.SphereGeometry(.029,16,12),new THREE.MeshBasicMaterial({color:0xffdfab,transparent:true,depthTest:false}));marker.position.copy(room.target);marker.renderOrder=12;scene.add(marker);
const shadowCanvas=document.createElement('canvas');shadowCanvas.width=shadowCanvas.height=128;
const shadowContext=shadowCanvas.getContext('2d');
const falloff=shadowContext.createRadialGradient(64,64,6,64,64,63);
falloff.addColorStop(0,'rgba(0,0,0,0.70)');falloff.addColorStop(.43,'rgba(0,0,0,0.40)');falloff.addColorStop(1,'rgba(0,0,0,0)');
shadowContext.fillStyle=falloff;shadowContext.fillRect(0,0,128,128);
const shadow=new THREE.Mesh(new THREE.PlaneGeometry(1.35,1.65),new THREE.MeshBasicMaterial({map:new THREE.CanvasTexture(shadowCanvas),transparent:true,depthWrite:false}));
shadow.rotation.x=-Math.PI/2;shadow.position.set(5.5,.014,5.46);scene.add(shadow);
const scanGeo=new THREE.PlaneGeometry(8,3.25);const scan= new THREE.Mesh(scanGeo,new THREE.MeshBasicMaterial({color:0x8bdacb,transparent:true,depthWrite:false,side:THREE.DoubleSide}));scan.position.set(4,1.625,0); scene.add(scan);
const scanEdge=lines([[[0,0,0],[8,0,0]],[[0,0,0],[0,3.25,0]],[[8,0,0],[8,3.25,0]]],0x9fded4,0);scene.add(scanEdge);
const clamp=n=>Math.max(0,Math.min(1,n));
function ease(t,a,b){const k=clamp((t-a)/(b-a));return k*k*(3-2*k);}
function mix(a,b,k){return a+(b-a)*k;}
const thresholds=[5.35,7.1,8.8,10.4];
const ui=id=>document.getElementById(id);
const progress=[...document.querySelectorAll('.path span')];
const labels=[['空间检索','椅子藏在<br>哪一格？','从整间客厅<br>开始定位。','房间剖视'],['空间采样','把房间<br>变成点阵。','每个发亮的节点，<br>都对应一个空间位置。','表面体素与采样点'],['八叉树检索','只沿一条<br>分支深入。','选中一格，<br>边长减半。','当前检索区域'],['定位结果','找到<br>椅座中心。','亮点落在椅座上。','椅座采样点']];
const captions=[[0,'关键在下一步。'],[1.3,'房间变透明，每个方块都是标准的三维空间矩阵点。'],[6.0,'AI 从粗到细逐层递归——'],[8.45,'在粗层级理解布局，细层级计算细节。']];
let prevText=-1,prevLevel=-1;
const focus=new THREE.Vector3(), finalFocus=new THREE.Vector3(5.5,.85,5.5);
window.drawFrame=function drawFrame(t){
  const voxel=ease(t,1.55,3.68),search=ease(t,5.2,6.1), approach=ease(t,7.0,11.45);
  const stage=t<1.78?0:t<5.4?1:t<10.55?2:3;
  const level=t<thresholds[1]?0:t<thresholds[2]?1:t<thresholds[3]?2:3;
  if (stage!==prevText){const [k,h,d,c]=labels[stage];ui('stage-label').textContent=k;ui('title').innerHTML=h;ui('detail').innerHTML=d;ui('figure-caption').textContent=c;prevText=stage;}
  if(level!==prevLevel){const m=cellsByLevel[level];ui('level').textContent='L'+level;ui('edge').textContent=m.side.toFixed(2)+' m';ui('address').textContent='('+m.index.join(', ')+')';progress.forEach((s,i)=>s.classList.toggle('active',i<=level));prevLevel=level;}
  ui('sub').textContent=captions.filter(([start])=>t>=start).at(-1)[1];
  const localTime=t-[0,1.78,5.4,10.55][stage]; const reveal=stage===0?1:ease(localTime,0,.24);
  const exit=stage<3?1-ease(t,[1.78,5.4,10.55][stage]-.17,[1.78,5.4,10.55][stage]):1;
  for(const key of ['title','detail','stage-label']){ui(key).style.opacity=String(reveal*exit);ui(key).style.transform='translateY('+((1-reveal)*9)+'px)';}
  const closeup=ease(t,9.2,11.65);const solid=mix(1,.16,voxel)*(1-.94*approach);
  for(const mat of furnitureMaterials.values()){mat.opacity=solid;mat.depthWrite=solid>.8;}
  for(const part of surroundings) part.visible=solid>.013;
  for(const edge of traces)edge.material.opacity=edge.userData.baseOpacity*solid;
  cubeMat.opacity=voxel*(.6-.38*search)*(1-.99*approach);cubes.visible=cubeMat.opacity>.008;
  dots.material.opacity=voxel*(.70-.30*search)*(1-.98*approach);dots.visible=dots.material.opacity>.012;
  const sweep=ease(t,1.55,3.65);scan.position.z=8*sweep;scanEdge.position.z=8*sweep;const sweepGain=Math.sin(Math.PI*sweep);scan.material.opacity=sweepGain*.095;scanEdge.material.opacity=sweepGain*.86;scan.visible=scanEdge.visible=sweepGain>.01;
  axes.visible=approach<.8;axes.material.opacity=.58*(1-approach);groundGrid.material.opacity=.16*(1-.76*approach);
  volumes.forEach((v,i)=>{
    const start=thresholds[i],next=thresholds[i+1]??14;
    const arrive=ease(t,start-.14,start+.25),leave=ease(t,next-.16,next+.58);
    let visible=arrive*(1-leave*.97);if(i===3)visible*=1-.42*ease(t,11.4,12.35);
    v.shell.visible=visible>.015;v.frame.material.opacity=.82*visible;v.braceMaterial.opacity=visible;v.guides.material.opacity=i<3?.42*visible*ease(t,start+.33,start+.67)*(1-ease(t,next-.05,next+.16)):0;
  });
  marker.visible=t>=10.4;marker.scale.setScalar(1+.75*(1-ease(t,10.4,11.0)));marker.material.opacity=ease(t,10.34,10.68);
  const opening=ease(t,0,5);const zoom1=ease(t,6.55,8.10),zoom2=ease(t,8.55,10.1),zoom3=ease(t,10.2,11.95);
  const near=.29*zoom1+.38*zoom2+.33*zoom3;
  focus.set(4,1.62+.09*opening,3.95).lerp(finalFocus,near);
  const height=10.0-.45*opening-2.47*zoom1-2.68*zoom2-1.93*zoom3;
  const az=.72+.082*opening-.32*closeup,tilt=.54-.26*closeup;
  camera.position.set(focus.x+18*Math.sin(az)*Math.cos(tilt),focus.y+18*Math.sin(tilt),focus.z+18*Math.cos(az)*Math.cos(tilt));camera.lookAt(focus);
  camera.top=height/2;camera.bottom=-height/2;camera.right=height*viewport.w/viewport.h/2;camera.left=-camera.right;camera.updateProjectionMatrix();renderer.render(scene,camera);
};
window.addEventListener('hf-seek',e=>{if(Number.isFinite(e.detail?.time))window.drawFrame(e.detail.time);});
window.drawFrame(0);
