import * as THREE from 'three';
import model from './assets/table/table-mesh.json';

const tag=id=>document.getElementById(id);
const smooth=(t,a,b)=>{const p=Math.max(0,Math.min(1,(t-a)/(b-a)));return p*p*(3-2*p);};
const features=[
  [1.25,'顶点','挡笔槽的一个角点'],
  [2.45,'线框','沿着包边观察轮廓'],
  [3.12,'面','整块倾斜的绘图面'],
  [3.90,'实体','抽屉面板有厚度'],
  [4.58,'贯穿孔','黄铜工具架 · 孔径 22 mm'],
  [5.35,'尺寸标注','绘图板宽 1120 mm'],
];
export function createIntro(canvas){
  const renderer=new THREE.WebGLRenderer({canvas,alpha:true,antialias:true,preserveDrawingBuffer:true});
  renderer.setSize(1920,1080,false);renderer.setClearColor(0,0);
  const scene=new THREE.Scene();
  const camera=new THREE.OrthographicCamera(-1550,1550,871.875,-871.875,1,8500);
  scene.add(new THREE.HemisphereLight(0xfff8e9,0x79929b,2.0));
  const keyLight=new THREE.DirectionalLight(0xffe9c9,2.15);keyLight.position.set(-750,1800,1100);scene.add(keyLight);
  const fill=new THREE.DirectionalLight(0xa4dbdd,1.4);fill.position.set(500,850,-900);scene.add(fill);
  const groups=new Map();
  for(const g of model.groups){
    const part=new THREE.Group();scene.add(part);
    const geometry=new THREE.BufferGeometry();
    geometry.setAttribute('position',new THREE.Float32BufferAttribute(g.vertices,3));
    geometry.setIndex(g.triangles);geometry.computeVertexNormals();
    const color=new THREE.Color(g.color);
    const material=new THREE.MeshStandardMaterial({color,metalness:g.role==='brass'?.48:.15,roughness:.65,polygonOffset:true,polygonOffsetFactor:1,polygonOffsetUnits:1});
    part.add(new THREE.Mesh(geometry,material));
    const segments=[];
    for(const edge of g.edges)for(let i=0;i+5<edge.length;i+=3)segments.push(...edge.slice(i,i+6));
    const lines=new THREE.BufferGeometry();lines.setAttribute('position',new THREE.Float32BufferAttribute(segments,3));
    const wire=new THREE.LineSegments(lines,new THREE.LineBasicMaterial({color:0x8eaba9,transparent:true,opacity:.18}));part.add(wire);
    groups.set(g.name,{part,offset:new THREE.Vector3(...g.explode),material,color,wire});
  }
  const hole=model.annotations.find(a=>a.kind==='hole');
  const ring=new THREE.Mesh(new THREE.RingGeometry(hole.diameter_mm/2,hole.diameter_mm/2+3.4,48),new THREE.MeshBasicMaterial({color:0xffc57b,depthTest:false}));
  ring.rotation.x=-Math.PI/2;ring.position.fromArray(hole.point);ring.renderOrder=5;groups.get(hole.partName).part.add(ring);
  const warm=new THREE.Color(0xf9bb74),cool=new THREE.Color(0x9cebdc);
  function project(a,p){
    const v=new THREE.Vector3(...a);p.localToWorld(v);v.project(camera);
    return [(v.x+1)*960,(1-v.y)*540];
  }
  function leader(an,idx){
    const part=groups.get(an.partName).part;const [x,y]=project(an.point,part);
    const dot=tag('cad-mark');dot.setAttribute('cx',x);dot.setAttribute('cy',y);dot.setAttribute('r',idx===0?9:6);
    let d,tx,ty;
    if(an.endpoints){
      const [a,b]=an.endpoints.map(p=>project(p,part));
      const up=-47;d='M'+a+' v'+(up-7)+' m0 7 L'+b[0]+' '+(b[1]+up)+' v-7 M'+b+' v'+up;
      tx=(a[0]+b[0])/2;ty=(a[1]+b[1])/2+up-12;
    }else{
      const right=x<1440;const sign=right?1:-1;tx=THREE.MathUtils.clamp(x+sign*188,680,1580);ty=Math.max(110,y-87);
      d='M'+x+' '+y+' L'+(x+sign*76)+' '+(ty+16)+' H'+tx;
    }
    const text=tag('hole-text');text.setAttribute('x',tx);text.setAttribute('y',ty);
    text.setAttribute('text-anchor',an.endpoints?'middle':x<1440?'start':'end');
    text.textContent=an.label;tag('hole-path').setAttribute('d',d);
    const bounds=text.getBBox(), bg=tag('cad-tag-bg');
    bg.setAttribute('x',bounds.x-8);bg.setAttribute('y',bounds.y-3);
    bg.setAttribute('width',bounds.width+16);bg.setAttribute('height',bounds.height+6);
  }
  return {draw(t){
    const idx=features.filter(f=>t>=f[0]).length-1;
    const an=model.annotations[idx];
    const explode=smooth(t,.55,3.4)*(1-smooth(t,5.85,6.45));
    const crossfade=smooth(t,6.04,6.54);
    const look=new THREE.Vector3(-286,530+72*explode,110);
    const yaw=.58+.095*smooth(t,0,8.8);
    camera.position.copy(look).add(new THREE.Vector3(2500*Math.sin(yaw),1140,2500*Math.cos(yaw)));
    camera.lookAt(look);camera.zoom=1.03-.10*explode;camera.updateProjectionMatrix();camera.updateMatrixWorld();
    for(const [name,g] of groups){
      const active=an && name===an.partName;
      g.part.position.copy(g.offset).multiplyScalar(explode);
      g.material.color.copy(g.color);
      if(active)g.material.color.lerp(idx===2?cool:warm,idx===0?.3:.56);
      g.material.emissive.setHex(active?0x31241d:0);
      const outline=idx===1;
      g.wire.material.opacity=outline?(active?.98:.70):(active?.72:.18);
      g.wire.material.color.copy(active?warm:cool);
      g.part.updateMatrixWorld();
    }
    ring.visible=idx===4;
    tag('cad-stage-title').textContent=idx<0?'拆开制图桌':features[idx][1];
    tag('cad-stage-detail').textContent=idx<0?model.stats.solids+' 个实体 · '+model.stats.faces+' 个面':features[idx][2];
    if(an)leader(an,idx);
    tag('hole-annotation').style.opacity=String(an?1-crossfade:0);
    tag('hole-annotation').style.visibility=an && crossfade<1?'visible':'hidden';
    tag('cad-id').style.opacity=String(1-smooth(t,5.87,6.06));
    tag('relay').style.opacity=String(crossfade*(1-smooth(t,14.18,15.44)));
    tag('diagram').style.opacity=String(1-crossfade);
    renderer.render(scene,camera);
  }};
}
