import * as THREE from 'three';
import { sampleRoom } from './finale.js';

const clamp = n => Math.max(0,Math.min(1,n));
const curve = (t,a,b) => {
  const p=clamp((t-a)/(b-a)); return p*p*(3-2*p);
};
const roomEye = new THREE.Vector3(2.113735,7.675681,14.023449);
const roomAim = roomEye.clone().addScaledVector(new THREE.Vector3(.143462,-.495673,-.856579).normalize(),13);
const roomUp = new THREE.Vector3(.079783,.868508,-.489213).normalize();
const fov = 2*THREE.MathUtils.radToDeg(Math.atan(360/1277.39676));

const exteriorEye = new THREE.Vector3(-8.5991,10.1724,18.8265);
const exteriorAim = exteriorEye.clone().addScaledVector(new THREE.Vector3(.503603,-.369451,-.780954),15);
const exteriorUp = new THREE.Vector3(.202685,.929246,-.308902);
const exteriorFov=36.3518;
const imageWidth=1280, imageHeight=720;
const zoom=1.20, pivotX=779, pivotY=385;

function sourceView(){
  const camera=new THREE.PerspectiveCamera(fov,16/9,.1,80);
  camera.position.copy(roomEye);camera.up.copy(roomUp);camera.lookAt(roomAim);camera.updateMatrixWorld(true);
  return camera;
}

// The three visible sides are rectified directly from the finished house in the user's recording.
function splitExterior(front,left,roof){
  const extents=[8,5.81208,5.75185];
  const count=[16,12,12], units=extents.map((value,i)=>value/count[i]);
  const boxes=[],uv=[];
  for(let y=0;y<count[1];y++)for(let x=0;x<count[0];x++)for(let z=0;z<count[2];z++){
    if(x>0&&x<count[0]-1&&y>0&&y<count[1]-1&&z>0&&z<count[2]-1)continue;
    boxes.push([x,y,z]);
    uv.push(x/count[0],y/count[1],z/count[2]);
  }
  const face=(image,axis,mirror)=>{
    const m=new THREE.MeshBasicMaterial({map:image,transparent:true});
    m.onBeforeCompile=shader=>{
      shader.vertexShader='attribute vec3 baseUV;\n'+shader.vertexShader;
      const width=axis==='x'?count[2]:count[0],height=axis==='y'?count[2]:count[1];
      const xx=axis==='x'?'baseUV.z':'baseUV.x', yy=axis==='y'?'1.0-baseUV.z-'+(1/height).toFixed(8):'baseUV.y';
      const offset=mirror?'1.0-('+xx+')-'+(1/width).toFixed(8):xx;
      shader.vertexShader=shader.vertexShader.replace('#include <uv_vertex>',
        '#include <uv_vertex>\n vMapUv = vMapUv*vec2('+1/width+','+1/height+') + vec2('+offset+','+yy+');');
    };
    m.customProgramCacheKey=()=>axis+String(mirror);
    return m;
  };
  const geo=new THREE.BoxGeometry(...units);
  geo.setAttribute('baseUV',new THREE.InstancedBufferAttribute(new Float32Array(uv),3));
  const materials=[face(left,'x',true),face(left,'x',false),face(roof,'y',false),face(roof,'y',false),face(front,'z',false),face(front,'z',true)];
  const shell=new THREE.InstancedMesh(geo,materials,boxes.length);
  shell.frustumCulled=false;
  const position=new THREE.Vector3(),scale=new THREE.Vector3(),matrix=new THREE.Matrix4(),rotation=new THREE.Quaternion();
  function draw(t){
    const divide=curve(t,21.95,22.48);
    boxes.forEach(([x,y,z],i)=>{
      const delay=(x/count[0]+z/count[2])*.30;
      const outer=y===count[1]-1 || z===count[2]-1 || x===0 || x===count[0]-1;
      const removal=outer?curve(t,22.76+delay,24.25+delay):curve(t,24.52,25.36);
      const ratio=(1-.13*divide)*(1-removal);
      scale.setScalar(Math.max(.00005,ratio));
      position.set((x+.5)*units[0],-.60+(y+.5)*units[1]+removal*.29,(z+.5)*units[2]);
      matrix.compose(position,rotation,scale);shell.setMatrixAt(i,matrix);
    });
    shell.instanceMatrix.needsUpdate=true;
  }
  return {mesh:shell,draw};
}

function remesh(points,pitch,source,pixels){
  const occupied=new Map(),p=new THREE.Vector3();
  const w=pixels.width,h=pixels.height,data=pixels.data;
  for(const [x,y,z] of points){
    const a=Math.floor(x/pitch),b=Math.floor(y/pitch),c=Math.floor(z/pitch);
    const key=a+','+b+','+c;
    if(!occupied.has(key))occupied.set(key,{x:(a+.5)*pitch,y:(b+.5)*pitch,z:(c+.5)*pitch,r:0,g:0,b:0,n:0});
    const cell=occupied.get(key);p.set(x,y,z).project(source);
    const u=Math.max(0,Math.min(w-1,Math.round((.5+.5*p.x)*(w-1))));
    const v=Math.max(0,Math.min(h-1,Math.round((.5-.5*p.y)*(h-1))));
    const i=(v*w+u)*4;
    cell.r+=data[i];cell.g+=data[i+1];cell.b+=data[i+2];cell.n++;
  }
  const cells=[...occupied.values()];
  const geo=new THREE.BoxGeometry(pitch*.965,pitch*.965,pitch*.965);
  const mat=new THREE.MeshBasicMaterial({transparent:true});
  const mesh=new THREE.InstancedMesh(geo,mat,cells.length);mesh.frustumCulled=false;
  const m=new THREE.Matrix4(),color=new THREE.Color();
  cells.forEach((c,i)=>{
    mesh.setMatrixAt(i,m.makeTranslation(c.x,c.y,c.z));mesh.setColorAt(i,color.setRGB(c.r/c.n/255,c.g/c.n/255,c.b/c.n/255,THREE.SRGBColorSpace));
  });return mesh;
}

export function createMinecraft(canvas){
  canvas.width=1600;canvas.height=900;
  const output=canvas.getContext('2d',{alpha:true});
  const surface=document.createElement('canvas');
  const renderer=new THREE.WebGLRenderer({canvas:surface,alpha:true,antialias:true,preserveDrawingBuffer:true});
  renderer.setSize(1600,900,false);renderer.setClearColor(0x000000,0);
  const camera=sourceView(),calibrated=sourceView(),scene=new THREE.Scene();
  const loader=new THREE.TextureLoader();
  const url=name=>new URL('assets/'+name,document.baseURI).href;
  function loadImage(name){const img=new Image();img.src=url(name);return img.decode().then(()=>img);}
  function loadFace(name){return loader.loadAsync(url('matchbox/'+name+'.webp')).then(tex=>{tex.colorSpace=THREE.SRGBColorSpace;return tex;});}
  const backdrop=output.createRadialGradient(870,480,20,870,480,1080);
  backdrop.addColorStop(0,'#283132');backdrop.addColorStop(.65,'#192124');backdrop.addColorStop(1,'#0c1319');
  const shadow=output.createRadialGradient(0,0,0,0,0,1);
  shadow.addColorStop(0,'rgba(1,5,9,.66)');shadow.addColorStop(1,'rgba(1,5,9,0)');
  let plates=[],split=null,levels=[],original=null,lastT=0;
  function draw(t){
    lastT=t;output.clearRect(0,0,1600,900);
    if(!split||t<16.88)return;
    output.save();output.globalAlpha=curve(t,16.88,17.44);
    output.scale(1600/imageWidth,900/imageHeight);
    output.fillStyle=backdrop;output.fillRect(0,0,imageWidth,imageHeight);
    const handoff=curve(t,21.95,22.28);
    if(t<23.7){
      output.save();output.translate(740,595);output.scale(445,48);output.globalAlpha*=curve(t,16.88,18)*(1-curve(t,22.24,23.7));
      output.fillStyle=shadow;output.fillRect(-1,-1,2,2);output.restore();
    }
    if(handoff<1){
      const i=Math.round(clamp((t-16.88)/(21.30-16.88))*105),slot=i%12;
      output.save();output.globalAlpha*=1-handoff;
      output.translate(pivotX,pivotY);output.scale(zoom,zoom);output.translate(-pivotX,-pivotY);
      output.drawImage(plates[Math.floor(i/12)],(slot%4)*568,Math.floor(slot/4)*460,568,460,474,75,710,576);
      output.restore();
    }
    const final=curve(t,27.70,30.35);
    if(t>=21.95&&final<1){
      const rotate=curve(t,22.55,27.40);
      camera.position.copy(exteriorEye).lerp(roomEye,rotate);
      camera.up.copy(exteriorUp).lerp(roomUp,rotate);
      const aim=exteriorAim.clone().lerp(roomAim,rotate);camera.lookAt(aim);
      camera.fov=exteriorFov+(fov-exteriorFov)*rotate;
      camera.updateProjectionMatrix();
      split.mesh.visible=t<25.39;if(split.mesh.visible)split.draw(t);
      levels.forEach((mesh,i)=>{
        const start=[23.23,25.0,26.65,28.05][i],end=[25.45,27.12,28.52,30.40][i];
        const opacity=curve(t,start,start+.55)*(1-curve(t,end-.56,end));
        mesh.visible=opacity>.003;mesh.material.opacity=opacity;
      });
      renderer.render(scene,camera);
      output.save();output.globalAlpha*=handoff;
      output.translate(pivotX,pivotY);output.scale(1+(zoom-1)*(1-rotate),1+(zoom-1)*(1-rotate));output.translate(-pivotX,-pivotY);
      output.drawImage(surface,0,0,imageWidth,imageHeight);output.restore();
    }
    if(final>0){output.globalAlpha*=final;output.drawImage(original,0,0,imageWidth,imageHeight);}
    output.restore();
  }
  const ready=Promise.all([
    Promise.all(Array.from({length:9},(_,i)=>loadImage('matchbox/build-'+i+'.webp'))),
    loadImage('refined-room.png'),loadFace('front'),loadFace('left'),loadFace('roof'),
  ]).then(([sprites,recorded,front,left,roof])=>{
    plates=sprites;original=recorded;split=splitExterior(front,left,roof);scene.add(split.mesh);
    const tex=document.createElement('canvas');tex.width=recorded.width;tex.height=recorded.height;
    const ctx=tex.getContext('2d',{willReadFrequently:true});ctx.drawImage(recorded,0,0);
    const pixels=ctx.getImageData(0,0,tex.width,tex.height);
    const {room,chair}=sampleRoom();
    levels=[.56,.28,.14,.077].map(pitch=>remesh([...room,...chair],pitch,calibrated,pixels));scene.add(...levels);
    draw(lastT);
  });
  return {draw,ready};
}
