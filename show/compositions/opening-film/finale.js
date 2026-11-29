import * as THREE from 'three';

const clamp = t => Math.max(0, Math.min(1, t));
function ease(t, start, end) {
  const u = clamp((t - start) / (end - start));
  return u * u * (3 - 2 * u);
}
const vec = (x,y,z) => new THREE.Vector3(x,y,z);
const target = vec(4.76, .60, 3.42);
const surfacePitch = .102;
const chairPitch = .039;
const fieldPitch = .48;
const coarsePitch = 16 * chairPitch;
const seatCenterY=.54, seatThickness=.052, legContactY=0, chairYaw=-.60;
const seatTop=seatCenterY+seatThickness/2;
export const seatMeasure={height:seatTop-legContactY,pitch:chairPitch,cells:(seatTop-legContactY)/chairPitch};

// The six fitted corners are the back wall and floor of the supplied 1280 × 720 end frame.
const sourceEye = vec(2.113735, 7.675681, 14.023449);
const sourceDirection = vec(.143462, -.495673, -.856579).normalize();
const sourceUp = vec(.079783, .868508, -.489213).normalize();
const sourceAim = sourceEye.clone().addScaledVector(sourceDirection, 13);
const sourceFov = 2 * THREE.MathUtils.radToDeg(Math.atan(360 / 1277.39676));

export function sampleRoom() {
  const room = new Map(), chair = new Map();
  function sample(x,y,z,layer,kind=0) {
    const item = layer === chair, pitch = item ? chairPitch : surfacePitch;
    const a = Math.round(x / pitch), b = Math.round(y / pitch), c = Math.round(z / pitch);
    layer.set(a+','+b+','+c, [a*pitch,b*pitch,c*pitch,kind]);
  }
  function sampleBox(box, yaw=0, localOrigin=null, layer=room, kind=0) {
    const [cx,cy,cz,wx,wy,wz]=box, extents=[wx,wy,wz], pitch=layer === chair ? chairPitch : surfacePitch;
    const co=Math.cos(yaw), si=Math.sin(yaw);
    for(let face=0;face<3;face++){
      const a=(face+1)%3,b=(face+2)%3, na=Math.max(1,Math.ceil(extents[a]/(pitch*.8))),nb=Math.max(1,Math.ceil(extents[b]/(pitch*.8)));
      for(let u=0;u<=na;u++)for(let v=0;v<=nb;v++)for(const sign of [-1,1]){
        const p=[0,0,0];p[face]=sign*extents[face]/2;p[a]=extents[a]*(u/na-.5);p[b]=extents[b]*(v/nb-.5);
        const x=p[0]+cx,y=p[1]+cy,z=p[2]+cz;
        sample(x*co+z*si+(localOrigin?.x??0),y+(localOrigin?.y??0),-x*si+z*co+(localOrigin?.z??0),layer,kind);
      }
    }
  }
  const box=(...p)=>sampleBox(p);
  // Rectangular platform, back wall and the original window cut-out.
  box(4,-.05,2.40,8,.10,4.8);
  box(4,-.33,5.00,8.03,.60,.40);
  box(4,-.33,5.21,8.03,.60,.018);
  box(.78,1.45,.035,1.56,2.90,.055);
  box(5.69,1.45,.035,4.62,2.90,.055);
  box(2.47,.38,.035,1.82,.76,.055);
  box(2.47,2.61,.035,1.82,.58,.055);
  box(2.47,1.54,.05,.07,1.58,.10);
  box(2.47,.78,.05,1.86,.06,.12);
  // Tall cabinet on the front left, daybed, central single bed, double bunk and armchairs.
  box(1.02,1.02,4.17,2.07,2.04,.55);
  box(1.68,.49,.71,2.30,.30,.92);box(1.68,.90,.18,2.27,.86,.18);
  box(4.69,.62,1.33,1.10,.24,2.24);box(4.69,1.18,.18,1.26,.55,.1);
  for(const x of [4.12,5.27])for(const z of [.2,2.4])box(x,.41,z,.068,.82,.068);
  for(const y of [.61,1.66])box(7.25,y,1.10,1.02,.25,1.85);
  for(const x of [6.69,7.82])for(const z of [.10,2.1])box(x,1.02,z,.085,2.04,.085);
  box(5.65,.49,.47,.40,.12,.48);box(5.65,.26,.47,.10,.50,.10);
  function sofa(x,z,angle,w,d) {
    const origin=vec(x,0,z);
    for(const p of [[0,.36,0,w,.27,d],[0,.71,-d*.41,w,.57,d*.19],[-w*.43,.54,.03,w*.13,.37,d*.82],[w*.43,.54,.03,w*.13,.37,d*.82]]){
      sampleBox(p,angle,origin);
    }
  }
  sofa(6.44,3.9,2.94,1.45,.94);
  sofa(3.00,4.02,-.53,1.03,1.40);
  // Bespoke folding chair at the recorded floor position; sample every part directly on one Cartesian lattice.
  const chairOrigin=vec(target.x,0,target.z);
  const yaw=chairYaw, co=Math.cos(yaw),si=Math.sin(yaw);
  function chairSample(x,y,z){sample(x*co+z*si+target.x,y,-x*si+z*co+target.z,chair,1);}
  function rail(a,b,radius) {
    const start=vec(...a),end=vec(...b),steps=Math.ceil(start.distanceTo(end)/(chairPitch*.52));
    const dir=end.clone().sub(start).normalize();
    const ortho=dir.clone().cross(Math.abs(dir.y)>.97?vec(1,0,0):vec(0,1,0)).normalize();
    const ortho2=dir.clone().cross(ortho).normalize(),p=new THREE.Vector3();
    for(let i=0;i<=steps;i++)for(let k=0;k<12;k++){
      const angle=k*Math.PI/6;
      p.copy(start).lerp(end,i/steps).addScaledVector(ortho,radius*Math.cos(angle)).addScaledVector(ortho2,radius*Math.sin(angle));
      chairSample(p.x,p.y,p.z);
    }
  }
  for(const x of [-.32,.32]){
    rail([x,legContactY,.37],[x,.78,-.29],.033);
    rail([x,0,-.38],[x,.63,.30],.032);
    rail([x,.49,-.23],[x,1.15,-.35],.035);
    rail([x,.47,.33],[x,.50,-.32],.029);
  }
  for(const z of [-.39,.37])rail([-.35,.029,z],[.35,.029,z],.03);
  for(let s=0;s<4;s++)sampleBox([0,seatCenterY,-.205+.14*s,.655,seatThickness,.113],yaw,chairOrigin,chair,1);
  sampleBox([0,.97,-.315,.70,.095,.055],yaw,chairOrigin,chair,1);
  sampleBox([0,1.10,-.351,.72,.095,.058],yaw,chairOrigin,chair,1);
  return { room:[...room.values()],chair:[...chair.values()] };
}

const vertex=`
attribute vec3 cell;
attribute float seed;
uniform float size, time, groupKind, focus, merge, parentPitch;
varying float noiseValue, distanceToEye, sweep, cutaway;
varying vec3 facet, unitCoord;
void main(){
  noiseValue=seed;
  vec3 parent=(floor(cell/parentPitch+0.00001)+0.5)*parentPitch;
  vec3 world=mix(cell,parent,merge)+position*size;
  unitCoord=position;
  vec4 mv=viewMatrix*vec4(world,1.);
  gl_Position=projectionMatrix*mv;
  distanceToEye=-mv.z;
  facet=normal;
  sweep=exp(-3.0*abs(cell.x*.37+cell.z*.64+cell.y*.38-(time-0.25)*1.92));
  cutaway=smoothstep(.28,1.50,distanceToEye);
}`;
const fragment=`
uniform float opacity, groupKind, focus, time;
varying float noiseValue, distanceToEye, sweep, cutaway;
varying vec3 facet, unitCoord;
void main(){
  float light=.18+.52*max(0.,facet.y)+.32*max(0.,facet.x)+.15*max(0.,facet.z);
  vec3 low=mix(vec3(.155,.465,.55),vec3(.23,.61,.74),noiseValue);
  vec3 col=mix(low,vec3(.68,.96,1.),clamp(light*.83+sweep*.47,0.,1.));
  float alpha=(.30+.38*light+.12*noiseValue)*opacity;
  if(groupKind>.5 && groupKind<1.5){
    vec3 gold=mix(vec3(.84,.39,.14),vec3(1.,.89,.66),clamp(light+.13*noiseValue,0.,1.));
    col=mix(col,gold,focus);
    alpha=(.42+.39*light+.12*noiseValue)*opacity;
  }
  if(groupKind>1.5){
    col=mix(vec3(.20,.47,.60),vec3(.78,.95,1.),light);
    alpha=(.14+.40*light+.14*noiseValue)*opacity;
  }
  if(groupKind>2.5){
    vec3 d=abs(unitCoord);
    float second=max(min(d.x,d.y),min(max(d.x,d.y),d.z));
    float edge=smoothstep(.465,.498,second);
    vec3 tone=mix(vec3(.20,.43,.49),vec3(.64,.84,.82),light);
    col=mix(tone,vec3(.12,.29,.32),edge*.64);
    alpha=opacity;
  }
  if(groupKind<.5) alpha*=mix(1.,.46+.52*exp(-.15*distanceToEye),focus);
  alpha*=cutaway;
  if(alpha<.007) discard;
  gl_FragColor=vec4(col,alpha);
}`;
function cubeCloud(cells,pitch,kind){
  const geom = new THREE.InstancedBufferGeometry();
  const single=new THREE.BoxGeometry(1,1,1);
  geom.index=single.index;geom.setAttribute('position',single.attributes.position);geom.setAttribute('normal',single.attributes.normal);
  const xyz=[],seeds=[];
  for(const [x,y,z] of cells){
    xyz.push(x,y,z);
    const n=Math.sin(x*18.11+y*7.63+z*32.43)*6457.14;seeds.push(n-Math.floor(n));
  }
  geom.setAttribute('cell',new THREE.InstancedBufferAttribute(new Float32Array(xyz),3));
  geom.setAttribute('seed',new THREE.InstancedBufferAttribute(new Float32Array(seeds),1));
  geom.instanceCount=cells.length;
  const material=new THREE.ShaderMaterial({
    uniforms:{opacity:{value:0},size:{value:pitch},time:{value:0},focus:{value:0},groupKind:{value:kind},merge:{value:0},parentPitch:{value:coarsePitch}},
    vertexShader:vertex,fragmentShader:fragment,transparent:true,depthWrite:kind===3,side:THREE.FrontSide
  });
  const mesh=new THREE.Mesh(geom,material);mesh.frustumCulled=false;
  mesh.renderOrder=kind===1?4:kind===2?1:2;
  function update(time,opacity,ratio,focus,merge=0){
    mesh.visible=opacity>.003;
    const u=material.uniforms;u.opacity.value=opacity;u.size.value=pitch*ratio;u.time.value=time;u.focus.value=focus;u.merge.value=merge;
  }
  return { mesh,update };
}

// Build an adaptive octree from the same samples that draw the room and chair.
// Cell indices are integers on the finest lattice. Every child belongs to
// exactly one parent, including cells on or below the zero planes.
const divisionStarts=[7.05,8.10,9.15,10.20];
const fillAfterSplit=.76;
export function gridReadout(localSeconds){
  const level=divisionStarts.filter(start=>localSeconds>=start).length;
  const side=coarsePitch/(2**level);
  const index=target.toArray().map(v=>Math.floor(v/side+1e-5));
  return {level,side,index};
}

function makeSubdivision(samples, scene) {
  const cells=[...samples.room,...samples.chair];
  const tiers=Array.from({length:5},()=>new Map());
  for(const [x,y,z,chair] of cells){
    const fine=[x,y,z].map(v=>Math.floor(v/chairPitch+1e-5));
    for(let depth=0;depth<tiers.length;depth++){
      const span=2**(4-depth);
      const index=fine.map(v=>Math.floor(v/span));
      const key=index.join(',');
      let cell=tiers[depth].get(key);
      if(!cell){cell={index,chair:false};tiers[depth].set(key,cell);}
      if(chair)cell.chair=true;
    }
  }
  const center=({index},pitch)=>index.map(v=>(v+.5)*pitch);
  const root=cubeCloud([...tiers[0].values()].map(cell=>center(cell,coarsePitch)),coarsePitch,3);
  scene.add(root.mesh);
  const octantGeometry=new THREE.BoxGeometry(1,1,1);
  const leaves=[];
  const splits=[];
  let activeParents=tiers[0];
  for(let depth=0;depth<divisionStarts.length;depth++){
    const parentSide=coarsePitch/(2**depth), childSide=parentSide/2;
    const children=[],parentCenters=[],occupancy=[],heat=[],delays=[];
    const retained=[];
    const nextParents=new Map();
    for(const parent of activeParents.values()){
      const parentPos=center(parent,parentSide);
      const distance=Math.hypot(parentPos[0]-target.x,parentPos[1]-target.y,parentPos[2]-target.z);
      // The camera follows the chair. More distant branches stop at larger leaves.
      if(distance>[Infinity,3.1,1.95,1.28][depth]){
        retained.push(parentPos);
        continue;
      }
      for(let i=0;i<8;i++){
        const index=parent.index.map((v,axis)=>v*2+((i>>axis)&1));
        children.push(...center({index},childSide));parentCenters.push(...parentPos);
        const key=index.join(',');
        const child=tiers[depth+1].get(key);
        if(child)nextParents.set(key,child);
        occupancy.push(child?1:0);heat.push(child?.chair?1:0);
        // Siblings begin together. The short travelling wave separates groups of parents.
        delays.push(Math.min(.17,distance*.026));
      }
    }
    activeParents=nextParents;
    if(retained.length){
      const leaf=cubeCloud(retained,parentSide,3);scene.add(leaf.mesh);leaves.push({depth,leaf});
    }
    const geometry=new THREE.InstancedBufferGeometry();
    geometry.index=octantGeometry.index;
    for(const attr of ['position','normal'])geometry.setAttribute(attr,octantGeometry.getAttribute(attr));
    for(const [name,data,n] of [['child',children,3],['parentCenter',parentCenters,3],['occupied',occupancy,1],['isChair',heat,1],['stagger',delays,1]]){
      geometry.setAttribute(name,new THREE.InstancedBufferAttribute(new Float32Array(data),n));
    }
    geometry.instanceCount=occupancy.length;
    const parentFill=depth===0?1:fillAfterSplit;
    const material=new THREE.ShaderMaterial({
      uniforms:{phase:{value:0},side:{value:childSide},startFill:{value:parentFill},
        endFill:{value:fillAfterSplit},alpha:{value:1},warmth:{value:0}},
      vertexShader:`
        attribute vec3 child,parentCenter;
        attribute float occupied,isChair,stagger;
        uniform float phase,side,startFill,endFill;
        varying float exists,chair,nearEye,pass,edgeWidth;
        varying vec3 face,localCoord;
        void main(){
          float t=clamp(phase-stagger,0.,1.);
          float open=smoothstep(.0,.36,t), settle=smoothstep(.38,.85,t);
          // At t=0 eight children tile the previous parent exactly.
          // The first movement opens the three cut planes; then the new cells settle.
          vec3 middle=parentCenter+(child-parentCenter)*mix(startFill,1.,open);
          float width=mix(startFill,.48,open);
          width=mix(width,endFill,settle);
          float emptyRemoval=smoothstep(.40,.83,t)*(1.-occupied);
          vec3 world=middle+position*side*width*(1.-emptyRemoval);
          vec4 mv=viewMatrix*vec4(world,1.);
          gl_Position=projectionMatrix*mv;
          exists=1.-emptyRemoval;chair=isChair;nearEye=smoothstep(.28,1.20,-mv.z);
          face=normal;localCoord=position;pass=open*(1.-settle);edgeWidth=open;
        }`,
      fragmentShader:`
        uniform float alpha,warmth;
        varying float exists,chair,nearEye,pass,edgeWidth;
        varying vec3 face,localCoord;
        void main(){
          float a=alpha*exists*nearEye;
          if(a<.015)discard;
          float light=.18+.52*max(0.,face.y)+.32*max(0.,face.x)+.15*max(0.,face.z);
          vec3 color=mix(vec3(.20,.43,.49),vec3(.64,.84,.82),light);
          color=mix(color,mix(vec3(.79,.44,.20),vec3(1.,.84,.58),light),warmth*chair);
          vec3 d=abs(localCoord);
          float second=max(min(d.x,d.y),min(max(d.x,d.y),d.z));
          color=mix(color,vec3(.12,.29,.32),smoothstep(.465,.498,second)*.64*edgeWidth);
          color+=vec3(.04,.17,.17)*pass;
          gl_FragColor=vec4(color,a);
        }`,
      transparent:true,depthWrite:true
    });
    const mesh=new THREE.Mesh(geometry,material);mesh.frustumCulled=false;
    mesh.renderOrder=3;scene.add(mesh);splits.push(mesh);
  }
  return function drawSubdivision(t,arrival,exit){
    const active=divisionStarts.filter(start=>t>=start).length-1;
    root.update(t,active<0?arrival:0,.02+.98*arrival,0);
    for(const {depth,leaf} of leaves){
      leaf.update(t,t>=divisionStarts[depth]?(1-exit)*(.65+.35*(1-ease(t,8.82,11))):0,fillAfterSplit,0);
    }
    for(const [i,mesh] of splits.entries()){
      mesh.visible=i===active && exit<1;
      if(!mesh.visible)continue;
      const uniforms=mesh.material.uniforms;
      uniforms.phase.value=(t-divisionStarts[i])/.93;
      uniforms.alpha.value=1-exit;
      uniforms.warmth.value=ease(t,7.64,10.95);
    }
  };
}
function drawSeatRuler(camera) {
  // Offset the dimension line outside the chair. Its extension lines terminate
  // on the front foot and front seat slat, with their true model-space heights.
  const project=(x,y,z)=>{
    const cos=Math.cos(chairYaw),sin=Math.sin(chairYaw);
    const p=vec(target.x+x*cos+z*sin,y,target.z-x*sin+z*cos).project(camera);
    return [(p.x+1)*960,(1-p.y)*540];
  };
  const foot=project(.32,legContactY,.37),seat=project(.32,seatTop,.27);
  const lower=project(.69,legContactY,.32),upper=project(.69,seatTop,.32);
  const path=['M'+foot+' L'+lower+' L'+upper+' L'+seat];
  for(let i=0;i<=Math.floor(seatMeasure.cells);i++){
    const y=legContactY+i*chairPitch;
    path.push('M'+project(.69,y,.32)+' L'+project(.69+(i%5===0?.052:.027),y,.32));
  }
  document.getElementById('ruler-path').setAttribute('d',path.join(' '));
  for(const [id,p] of [['foot-mark',foot],['seat-mark',seat]]){
    const dot=document.getElementById(id);dot.setAttribute('cx',p[0]);dot.setAttribute('cy',p[1]);
  }
}
function cellBrackets(scene,side,origin){
  const corners=[],frame=[],guides=[];
  const id = new THREE.Vector3();
  for(let axis=0;axis<3;axis++)for(const a of [0,1])for(const b of [0,1]){
    const first=[0,0,0],last=[0,0,0];const j=(axis+1)%3,k=(axis+2)%3;
    first[j]=last[j]=a;first[k]=last[k]=b;last[axis]=1;frame.push(first,last);
    for(const edge of [0,1]){
      const p=[...first],q=[...first];p[axis]=edge;q[axis]=edge===0?.105:.895;corners.push(p,q);
    }
    if(a===0){
      const p=[...first],q=[...last];p[j]=q[j]=.5;guides.push(p,q);
    }
  }
  function segments(coords,color,order){
    const geo=new THREE.BufferGeometry().setFromPoints(coords.map(p=>id.clone().fromArray(p).multiplyScalar(side).add(origin)));
    const line=new THREE.LineSegments(geo,new THREE.LineBasicMaterial({color,transparent:true,depthTest:false,depthWrite:false}));
    line.renderOrder=order;scene.add(line);return line.material;
  }
  const edge=segments(frame,0x8edbdc,5),parts=segments(corners,0xffca8e,6),div=segments(guides,0x85b6c4,5);
  return (opacity,split)=>{edge.opacity=opacity*.47;parts.opacity=opacity*.91;div.opacity=opacity*split*.43;};
}

export function createFinale(canvas) {
  const renderer=new THREE.WebGLRenderer({canvas,alpha:true,antialias:true,preserveDrawingBuffer:true,powerPreference:'high-performance'});
  renderer.setSize(1600,900,false);renderer.setPixelRatio(1);renderer.setClearColor(0,0);
  const camera=new THREE.PerspectiveCamera(sourceFov,16/9,.12,60);
  const scene=new THREE.Scene();
  const samples=sampleRoom();
  const cloud=cubeCloud(samples.room,surfacePitch,0),chair=cubeCloud(samples.chair,chairPitch,1);
  const drawSubdivision=makeSubdivision(samples,scene);
  const fieldCells=[];
  for(let x=-3;x<=20;x++)for(let y=0;y<=9;y++)for(let z=-4;z<=16;z++){
    if(x>3&&x<16&&z>0&&z<11&&y<6&&(x%2+y%2+z%2)!==0)continue;
    fieldCells.push([x*fieldPitch,y*fieldPitch,z*fieldPitch]);
  }
  const field=cubeCloud(fieldCells,fieldPitch,2);
  scene.add(cloud.mesh,chair.mesh,field.mesh);
  const starts=[5.9,...divisionStarts];
  const cages=starts.map(start=>{
    const {side,index}=gridReadout(start);
    return cellBrackets(scene,side,vec(...index.map(i=>i*side)));
  });
  const middleEye=vec(3.85,3.04,8.30),endEye=vec(6.47,1.49,5.85);
  const middleAim=vec(4.90,.95,3.1),endAim=vec(5.12,.46,3.18);
  const aim=new THREE.Vector3(),up=new THREE.Vector3(),eye=new THREE.Vector3();
  function draw(t){
    t=Math.max(0,Math.min(13,t));
    const morph=ease(t,.03,1.32);
    const contract=ease(t,.56,2.55);
    const focus=ease(t,8.1,11.6);
    const fine=ease(t,10.85,11.52);
    const light=ease(t,8.05,11.25);
    const arrival=ease(t,5.80,6.72);
    const fineVisible=1-arrival+fine;
    const coarse=arrival*(1-ease(t,8.10,9.85));
    const volume=ease(t,1.40,3.55);
    cloud.update(t,morph*(.94-.26*ease(t,3.8,6.6)-.58*fine)*fineVisible*(1-.42*fine),(.89-.605*contract)*(.17+.83*fineVisible),focus,1-fineVisible);
    drawSubdivision(t,arrival,fine);
    chair.update(t,morph*(.84+.16*light)*fineVisible,(.84-.565*contract)*(.17+.83*fineVisible),light,1-fineVisible);
    field.update(t,volume*(.34-.23*fine)*fineVisible,.083+.015*ease(t,3,7),focus);
    // With the coarse grid on screen, ease back to the registered room-wide camera.
    const travel=.57*ease(t,2,4.96)*(1-ease(t,5.02,6.14))+ease(t,7.97,10.36);
    const dive=ease(t,8.62,12.30);
    eye.copy(sourceEye).lerp(middleEye,travel).lerp(endEye,dive);
    aim.copy(sourceAim).lerp(middleAim,travel).lerp(endAim,dive);
    up.copy(sourceUp).lerp(vec(0,1,0),travel);
    camera.position.copy(eye);camera.up.copy(up);camera.lookAt(aim);
    camera.fov=sourceFov+1.38*travel+4.10*dive+5*coarse;camera.updateProjectionMatrix();
    cages.forEach((update,i)=>{
      const start=starts[i],next=starts[i+1]??14.4;
      const alpha=ease(t,start-.16,start+.26)*(1-.97*ease(t,next-.23,next+.39))*(1-.76*(i===4?ease(t,11.23,12.15):0));
      update(alpha,ease(t,start+.12,start+.46));
    });
    renderer.render(scene,camera);
    if(t>=9.82) drawSeatRuler(camera);
  }
  draw(0);
  return {draw};
}

