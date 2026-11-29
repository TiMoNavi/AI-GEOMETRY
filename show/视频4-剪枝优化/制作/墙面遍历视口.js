async data => {
  const T = await import('/node_modules/three/build/three.module.js');
  const V = (x,y,z) => new T.Vector3(x,y,z);
  const native = selector => document.querySelector(selector).cloneNode(true);
  const header = native('.editor-topbar'), left = native('.editor-rail-left'),
        right = native('.editor-rail-right'), toolbar = native('.editor-scene-controls'),
        sceneTools = native('.scene-tools');
  // Use the live build's native workbench controls and stylesheet.
  header.querySelector('h1').textContent='匿名房间几何识别';
  header.querySelector('.return-head')?.remove();
  toolbar.querySelector('button.view-mode').textContent='查看立方格';
  [...left.querySelectorAll('button'), ...right.querySelectorAll('button')].forEach(b=>b.setAttribute('aria-expanded','false'));
  const root = document.createElement('div');
  document.getElementById('root').replaceWith(root);
  root.append(header, left, right);
  root.innerHTML += '<main id="film"><div id="toolbar"></div><div id="stage"><div id="status"><div id="operation"></div><div id="current"></div><div id="measure"></div></div><canvas id="gizmo" width="180" height="170"></canvas><div id="address"></div></div></main><footer id="foot"><b>工作台复现</b><span id="source"></span><span id="counter"></span></footer>';
  document.querySelector('#toolbar').append(toolbar);
  document.querySelector('#stage').append(sceneTools);
  const css=document.createElement('style');
  css.textContent=`
   body{overflow:hidden;background:#192537}#film{position:fixed;inset:52px 50px 35px 54px;margin:0;padding:0;max-width:none;display:flex;flex-direction:column}
   .editor-topbar{position:fixed;inset:0 0 auto;height:52px}.editor-rail{position:fixed;top:52px;bottom:35px}.editor-rail-left{left:0;width:54px}.editor-rail-right{right:0;width:50px}
   #toolbar{background:#1b293b;height:37px;border-bottom:1px solid #39485f;display:flex;align-items:center;padding-left:10px;flex:none}.editor-scene-controls{position:static}
   #stage{position:relative;isolation:isolate;flex:1;min-height:0;overflow:hidden;background:radial-gradient(ellipse at 42% 38%,#24354b 0%,#1d2b3e 57%,#182436 100%)}
   #stage>canvas:first-child{position:absolute;inset:0}
   #status{position:absolute;z-index:2;left:14px;top:14px;border:1px solid #526378aa;border-radius:5px;background:#172334ee;min-width:204px;padding:9px 13px;box-shadow:0 1px 5px #0c152833;color:#dae6f3;pointer-events:none}
   #operation{font:600 15px/1.55 "Microsoft YaHei",sans-serif;color:#e3ebf7}
   #current,#measure{font:13px/1.69 Consolas,"Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums}#current{color:#ffcd85}#measure{color:#adbfce}
   #gizmo{width:75px;height:71px;position:absolute;z-index:2;right:9px;top:9px}
   #address{position:absolute;z-index:2;background:#162234ed;border:1px solid #bc9c69cc;border-radius:3px;padding:2px 6px;color:#ffce86;font:600 12px/1.4 Consolas,"Microsoft YaHei",sans-serif;white-space:nowrap;pointer-events:none}
   #foot{position:fixed;inset:auto 0 0;display:flex;align-items:center;gap:16px;height:35px;padding:0 14px;background:#192537;border-top:1px solid #3c4c61;font:13px/1.4 Consolas,"Microsoft YaHei",sans-serif;color:#b5c4d4}#foot b{color:#bbcce0;font-size:12px}#counter{margin-left:auto;color:#d2e0eb}
   .scene-tools{z-index:3;background:#192638;color:#d1dfed;border:1px solid #43546a}.scene-tools button{background:#1b293b;color:#d1dfed;border-color:#3b4d62}.editor-header-tools,.editor-scene-stats{font-size:12px}`;
  document.head.append(css);
  const stage=document.querySelector('#stage'), width=stage.clientWidth, height=stage.clientHeight;
  const renderer=new T.WebGLRenderer({antialias:true,alpha:true,preserveDrawingBuffer:true});
  renderer.setClearColor(0,0); renderer.setPixelRatio(1.5); renderer.setSize(width,height);
  stage.prepend(renderer.domElement);
  const scene=new T.Scene(), camera=new T.OrthographicCamera(-1,1,1,-1,.02,150);
  camera.up.set(0,0,1);
  scene.add(new T.HemisphereLight(0xf6faff,0x8595aa,1.47));
  const key=new T.DirectionalLight(0xfff4de,2.1); key.position.set(6,3,10); scene.add(key);
  const fill=new T.DirectionalLight(0xc8e3fc,.65); fill.position.set(-2,-6,4); scene.add(fill);
  const grid=new T.GridHelper(42,210,0x598097,0x475a70);
  grid.rotation.x=Math.PI/2;grid.position.z=-.015;grid.material.transparent=true;grid.material.opacity=.4;
  scene.add(grid);
  const major=new T.GridHelper(42,42,0x7797a7,0x526e88);major.rotation.x=Math.PI/2;
  major.position.z=-.014;major.material.transparent=true;major.material.opacity=.52;scene.add(major);
  const colors={west:0xbbc9d5,south:0xa4b7c9,east:0x91a5b6,floor:0x8e9ba9,
    frame:0x86a5af,drawing:0x71959f,furniture:0xb1a38e,window:0x819ca8,glass:0x83bbc6};
  function surface(positions, color, edge){
    const geometry=new T.BufferGeometry();
    geometry.setAttribute('position',new T.Float32BufferAttribute(positions,3));geometry.computeVertexNormals();
    const material=new T.MeshStandardMaterial({color,roughness:.83,metalness:.02,side:T.DoubleSide,transparent:true,depthWrite:true,polygonOffset:true,polygonOffsetFactor:1,polygonOffsetUnits:1});
    const mesh=new T.Mesh(geometry,material);
    // EdgesGeometry merges coplanar triangles, so only physical mesh creases are visible.
    const outline=new T.LineSegments(new T.EdgesGeometry(geometry,24),new T.LineBasicMaterial({color:edge,transparent:true,opacity:.8}));
    scene.add(mesh,outline);
    return {mesh,outline};
  }
  const parts=data.parts.map(([kind,pos])=>({kind,...surface(pos,colors[kind],0x405264)}));
  const clips=data.clip.map(pos=>surface(pos,0xe5ac69,0x513c27));
  const size=data.size, origin=V(...data.origin);
  function cell(d,m){
    const s=size/(2**d), c=origin.clone().addScalar(s/2);
    for(let i=0;i<d;i++)for(let k=0;k<3;k++)c.setComponent(k,c.getComponent(k)+(((m>>(3*i+k))&1)<<i)*s);
    return {d,m,c,s};
  }
  const sample=[cell(2,6),cell(3,50),cell(4,404)];
  const co=data.coarse.map(([d,m,a])=>({...cell(d,m),a})).sort((a,b)=>a.d-b.d||a.m-b.m);
  const path=data.walk.map(([d,m,a])=>({...cell(d,m),a}));
  const successes=[], cumulative=[];
  for(const node of path){if(node.a==='select')successes.push(node);cumulative.push(successes.length)}
  const cubes=new T.InstancedMesh(new T.BoxGeometry(1,1,1),new T.MeshStandardMaterial({color:0x7dc5b6,roughness:.9}),successes.length);
  const transform=new T.Object3D();
  successes.forEach((p,i)=>{
    transform.position.copy(p.c);transform.scale.setScalar(p.s*.80);transform.updateMatrix();cubes.setMatrixAt(i,transform.matrix);
    const tone=new T.Color().setRGB(.71+.25*p.c.x/5.3,.81+.16*p.c.z/3.2,.86+.10*p.c.y/4.2);
    cubes.setColorAt(i,tone);
  });
  cubes.computeBoundingSphere();cubes.count=0;scene.add(cubes);
  // Screen-space edges keep a sub-decimetre cell visible in the full-room view.
  const hudCanvas=document.createElement('canvas');hudCanvas.width=width*1.5;hudCanvas.height=height*1.5;
  Object.assign(hudCanvas.style,{position:'absolute',inset:'0',width:'100%',height:'100%',pointerEvents:'none',zIndex:1});stage.insertBefore(hudCanvas,document.querySelector('#status'));
  const hud=hudCanvas.getContext('2d');hud.scale(1.5,1.5);
  const viewportProjected=q=>{const p=q.clone().project(camera);return [(p.x+1)*width/2,(-p.y+1)*height/2,p.z]};
  const edgePairs=[[0,1],[0,2],[0,4],[1,3],[1,5],[2,3],[2,6],[3,7],[4,5],[4,6],[5,7],[6,7]];
  function corners(n){return Array.from({length:8},(_,i)=>V(...[0,1,2].map(k=>n.c.getComponent(k)+(i&(1<<k)?1:-1)*n.s/2)))}
  function box(n, stroke, thickness, fillColor=null, visibleFacesOnly=false){
    if(!n || thickness<=0)return;
    const pts=corners(n).map(viewportProjected);
    const faces=[[1,3,7,5],[2,6,7,3],[4,5,7,6]];
    if(fillColor){hud.fillStyle=fillColor;for(const face of faces){
      hud.beginPath();face.forEach((j,k)=>k?hud.lineTo(pts[j][0],pts[j][1]):hud.moveTo(pts[j][0],pts[j][1]));hud.closePath();hud.fill();
    }}
    hud.strokeStyle=stroke;hud.lineWidth=thickness;hud.lineJoin='round';hud.lineCap='round';hud.beginPath();
    for(const [a,b] of edgePairs){if(visibleFacesOnly && a===0)continue;hud.moveTo(pts[a][0],pts[a][1]);hud.lineTo(pts[b][0],pts[b][1]);}hud.stroke();
  }
  const amber='#ffc778';
  const clamp=x=>Math.min(1,Math.max(0,x)),step=x=>{let u=clamp(x);return u*u*(3-2*u)};
  const mix=(a,b,u)=>a*(1-u)+b*u;
  function interpolate(t,keys,smooth=true){
    if(t<=keys[0][0])return keys[0][1];
    for(let i=1;i<keys.length;i++)if(t<=keys[i][0]){
      const [a,v]=keys[i-1],[b,w]=keys[i];let u=clamp((t-a)/(b-a));if(smooth)u=step(u);
      return Array.isArray(v)?v.map((n,k)=>mix(n,w[k],u)):mix(v,w,u);
    }
    return keys.at(-1)[1];
  }
  const rootView=[3.10,3.17,3.195,11.05,.91,1.29,.77], roomView=[2.37,1.95,1.53,6.25,.9,1.2,.7];
  const selectedView=[.255,2.538,2.102,.64,1.0,.38,.23], wideDfs=[2.48,2.10,1.51,6.55,.93,1.25,.79];
  const cams=[[0,roomView],[.48,roomView],[1.55,[.37,2.22,1.87,3.06,1,.56,.33]],[2.55,[.32,2.42,2.04,1.67,1,.49,.28]],[3.62,selectedView],[5.03,[.255,2.538,2.105,.64,1,.47,.25]],[6.43,rootView],[9.68,[3.10,3.17,3.195,11.05,1.02,1.22,.80]],[10.08,rootView],
   [10.88,[.75,.76,.70,2.85,1.02,1.18,.78]],[11.82,[.20,.25,.15,1.04,1.02,1.18,.78]],[12.7,[.04,.065,.085,.56,1.04,1.13,.74]],[13.42,[.07,.07,.10,.65,1.04,1.15,.75]],[14.10,[.20,.10,.09,.82,1.04,1.15,.75]],[14.68,[.70,.72,.64,2.82,1.05,1.18,.79]],[15.57,wideDfs],[17.96,[2.48,2.1,1.40,6.15,1.09,1.13,.76]]];
  const progressKeys=[[10,0],[10.33,1],[10.7,2],[11.07,3],[11.42,4],[11.76,5],[12.03,6],[12.27,9],[12.55,10],[12.86,11],[13.10,13],[13.57,13],[13.65,14],[13.97,19],[14.16,22],[14.47,85],[14.82,454],[15.2,1216],[15.72,3430],[16.56,12463],[17.46,path.length-1]];
  const fmt=n=>n.toLocaleString('en-US');
  const action={expand:'展开子格',select:'选中边界格',prune:'排除当前格'};
  function opacity(obj,value,edge=.72){
    obj.mesh.visible=value>.001;obj.outline.visible=value>.001;
    obj.mesh.material.opacity=value;obj.mesh.material.depthWrite=value>.58;
    obj.outline.material.opacity=edge*Math.pow(value,.75);
  }
  const get=id=>document.getElementById(id);
  function widget(){
    const cv=get('gizmo'),c=cv.getContext('2d');c.clearRect(0,0,180,170);
    c.fillStyle='#142033d9';c.beginPath();c.roundRect(7,4,166,158,12);c.fill();
    const axes=[V(1,0,0),V(0,1,0),V(0,0,1)],inv=camera.quaternion.clone().invert();
    const pts=Array.from({length:8},(_,i)=>V(...[0,1,2].map(k=>i&(1<<k)?1:-1)).applyQuaternion(inv));
    for(const [k,f] of [[0,[1,3,7,5]],[1,[2,6,7,3]],[2,[4,5,7,6]]]){
      if(axes[k].clone().applyQuaternion(inv).z<0)continue;c.fillStyle=['#b76255','#609d80','#628bc6'][k];c.beginPath();
      let xx=0,yy=0;f.forEach((j,i)=>{let p=pts[j],x=90+p.x*28,y=65-p.y*28;i?c.lineTo(x,y):c.moveTo(x,y);xx+=x;yy+=y});c.closePath();c.fill();c.strokeStyle='#23344a';c.lineWidth=1.3;c.stroke();
      c.fillStyle='white';c.textAlign='center';c.font='bold 17px Consolas';c.fillText(['+X','+Y','+Z'][k],xx/4,yy/4+5);
    }
    c.fillStyle='#b6c7d9';c.font='20px Microsoft YaHei';c.fillText('+Z 向上',90,148);
  }
  function draw(t){
    const cam=interpolate(t,cams),target=V(...cam.slice(0,3)),span=cam[3],v=V(...cam.slice(4)).normalize();
    camera.top=span/2;camera.bottom=-span/2;camera.right=span*width/(2*height);camera.left=-camera.right;
    camera.position.copy(target).addScaledVector(v,45);camera.lookAt(target);camera.updateProjectionMatrix();camera.updateMatrixWorld();
    hud.clearRect(0,0,width,height);widget();cubes.count=0;
    const isolate=step((t-2.67)/.82)*(1-step((t-5.0)/1.05));
    const coarseGhost=step((t-5.1)/.95)*(1-step((t-9.98)/.6));
    const dfsFade=step((t-10)/.65);
    parts.forEach(p=>{
       let value=({west:.95,east:.20,south:.96,floor:.9,drawing:.94,frame:1,window:1,glass:.31,furniture:1})[p.kind];
       value*=1-isolate;value*=1-.66*coarseGhost;value*=1-.77*dfsFade;
       opacity(p,value);
    });
    let active=null, tip='', op='',row='',measure='',source='',counter='';
    const traces=[];
    clips.forEach(p=>opacity(p,0));
    if(t<5.5){
      const stageIndex=t<1.66?0:t<2.76?1:2, current=sample[stageIndex];
      const fade=1-step((t-5.04)/.48);
      if(t>.25){opacity(clips[stageIndex],fade);active=current;tip='D'+current.d+' / M'+current.m;}
      op='递归取样';row=t<.25?'R00 / surface':tip+'   ·   '+current.s.toFixed(2)+' m';
      measure=t<1.66?'西侧墙面':t<2.76?'沿父格进入子格':'仅显示格内框边';
      source='R00 / surface　·　原网格裁片';counter='资产局部坐标　·　m';
      if(t>.25){for(let i=0;i<stageIndex;i++)traces.push([sample[i],'rgba(121,169,192,'+(.30*(1-isolate))+')',1]);
        traces.push([active,'rgba(255,197,117,'+(fade*(1-.70*isolate))+')',isolate>.9?1:2, 'rgba(247,179,85,'+(.035*(1-isolate))+')']);}
    }else if(t<10){
      const n=Math.floor(interpolate(t,[[5.5,0],[6.43,0],[6.62,1],[7.22,8],[7.53,8],[9.58,40]],false));
      const node=co[n],seen=co.slice(0,n+1), chosen=seen.filter(x=>x.a==='select').length;
      const allParents=co.filter(x=>x.d===1);
      active=node;op='广度优先 · 按层重放';row='D'+node.d+' / M'+node.m;measure='已收集粗格　'+chosen+' / 36';
      source='历史调用 #814　·　按深度重排';counter='已访问　'+(n+1)+' / 41';
      traces.push([co[0],'rgba(155,186,206,.42)',1.15]);
      if(node.d>0) allParents.forEach(p=>traces.push([p,'rgba(125,155,178,.20)',.75]));
      for(const p of seen)if(p.a==='select')traces.push([p,'rgba(112,212,185,.73)',1.15,'rgba(94,204,170,.042)']);
      traces.push([node,amber,2.25,'rgba(255,188,96,.10)']);tip='D'+node.d+' / M'+node.m;
    }else{
      const ix=Math.floor(interpolate(t,progressKeys,false)),node=path[ix], late=t>14.5;
      cubes.count=cumulative[ix];active=node;const ancestors=Array.from({length:node.d+1},(_,d)=>cell(d,node.m>>(3*(node.d-d))));
      op='深度优先 · 事件回放';row='D'+node.d+' / M'+node.m+'   ·   '+action[node.a];
      const coarse=ancestors[2];
      measure=(coarse?'粗格 D2/M'+coarse.m+'　':'')+'边界格　'+fmt(cumulative[ix]);source='历史调用 #829　·　原始事件顺序';counter='访问　'+fmt(ix+1)+' / 25,881';
      if(t>17.46){row='D6　·　边界格已收集';measure='边界格　12,805';active=null;}
      const parent=ancestors.at(-2);
      if(late && coarse && active)traces.push([coarse,'rgba(116,186,239,.88)',1.9,'rgba(104,178,235,.05)']);
      if(parent && t<14.5)for(let i=0;i<8;i++) traces.push([cell(parent.d+1,parent.m*8+i),'rgba(144,200,217,.44)',.9]);
      for(const p of ancestors.slice(2,-1))traces.push([p,'rgba(131,194,207,'+(late?.38:.58)+')',1.10]);
      if(t>=13.10&&t<13.69){
        // The next recorded address leaves D6/M7 for D5/M1. Recover their
        // least common ancestor geometrically to animate the implicit stack pop.
        const u=clamp((t-13.10)/.59),a=cell(6,7),b=cell(5,0),c=cell(4,0),d=cell(5,1);
        const knots=[a,b,c,d],section=Math.min(2,Math.floor(u*3)),w=step(u*3-section);
        active={...knots[section],s:mix(knots[section].s,knots[section+1].s,w),c:knots[section].c.clone().lerp(knots[section+1].c,w)};
        row=u<.65?'D6 → D5 → D4　·　回退':'D4 → D5　·　换兄弟格';tip=u<.65?'回到父格':'进入兄弟格';
      }else tip='D'+node.d+' / M'+node.m;
      if(active)traces.push([active,amber,2.25,'rgba(255,194,111,.12)']);
    }
    renderer.render(scene,camera);
    for(const args of traces)box(...args);
    const label=get('address');label.style.display=active&&t>.48?'block':'none';
    if(active){let coords=corners(active).map(viewportProjected);const ax=Math.max(...coords.map(p=>p[0])),ay=Math.min(...coords.map(p=>p[1]));
        label.textContent=tip;label.style.left=Math.min(width-120,Math.max(10,ax+5))+'px';label.style.top=Math.min(height-25,Math.max(12,ay+3))+'px';}
    get('operation').textContent=op;get('current').textContent=row;get('measure').textContent=measure;
    get('source').textContent=source;get('counter').textContent=counter;
  }
  window.renderInspection=draw; draw(0);
}
