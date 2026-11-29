(() => {
  const D=window.featureGeometry, here=new URL('分镜素材/',document.baseURI);
  const ice='#a9d8d5', gray='#819c9f', gold='#ffcd99', ink='#ddebe7', quiet='#729095';
  const pairColors=['#f6ba81','#7ed4cd','#b6bbe9'];
  const facesOfBox=[[0,1,3,2],[4,5,7,6],[0,1,5,4],[2,3,7,6],[0,2,6,4],[1,3,7,5]];
  const sides=[ [0,1],[0,2],[0,4],[1,3],[1,5],[2,3],[2,6],[3,7],[4,5],[4,6],[5,7],[6,7] ];
  const zero=[0,0,0];
  function image(src) {
    const im=new Image();im.onload=()=>window.dispatchEvent(new Event('boardassetready'));
    im.src=new URL(src,here).href;return im;
  }
  const atlas=image('queue-atlas.webp'), room=image('feature-room.webp');
  function ease(p,a,b){const t=Math.min(1,Math.max(0,(p-a)/(b-a)));return t*t*(3-2*t);}
  function mix(a,b,t){return a+(b-a)*t;}
  function xyz(a,b,t){return a.map((v,i)=>mix(v,b[i],t));}
  function text(c,str,x,y,size=17,color=ink,align='left'){
    c.font=size+'px "Field Sans","Microsoft YaHei",sans-serif';c.textAlign=align;c.textBaseline='middle';
    c.fillStyle=color;c.fillText(str,x,y);
  }
  function line(c,points,color,width=1,close=false,fill=null) {
    c.beginPath();c.moveTo(points[0][0],points[0][1]);
    for(const pt of points.slice(1))c.lineTo(pt[0],pt[1]);
    if(close)c.closePath();
    if(fill){c.fillStyle=fill;c.fill();}
    if(color){c.strokeStyle=color;c.lineWidth=width;c.stroke();}
  }
  function dot(c,x,y,tone,r=3.2){c.beginPath();c.arc(x,y,r,0,2*Math.PI);c.fillStyle=tone;c.fill();}
  function sprite(c,im,sx,sy,sw,sh,x,y,w,h){
    if(im.complete&&im.naturalWidth)c.drawImage(im,sx,sy,sw,sh,x,y,w,h);
  }
  function items(c,p) {
    const t=ease(p,.03,.15);
    const boxes=[[29,190],[228,193],[430,180]];
    const frame=(x,y,w,h,dx,dy,color)=>{
      const front=[[x,y],[x+w,y],[x+w,y+h],[x,y+h]];
      const back=front.map(([u,v])=>[u+dx,v+dy]);
      line(c,front,color,1,true);line(c,back,color,1,true);
      front.forEach((pt,i)=>line(c,[pt,back[i]],color,1));
    };
    frame(26,198,590,152,22,-24,'#7fa9ac52');
    boxes.forEach(([x,w],i)=>{
      c.save();c.globalAlpha=i===1?1:1-.69*t;
      if(i===0){
        sprite(c,atlas,0,0,464,520,x+1,244,87,94);
        sprite(c,atlas,464,0,464,520,x+82,244,88,94);
      }else if(i===1){
        sprite(c,atlas,3*464,0,464,520,x+3,201,115,132);
        sprite(c,atlas,4*464,0,464,520,x+86,265,98,65);
      }else if(room.complete&&room.naturalWidth){
        const s=Math.min(167/room.naturalWidth,125/room.naturalHeight);
        c.drawImage(room,x+8,336-room.naturalHeight*s,room.naturalWidth*s,room.naturalHeight*s);
      }
      const color=i===1&&t>.2?gold:'#81a7a662';
      frame(x,206,w,138,14,-20,color);
      text(c,['球体 / 方体','火箭 / 平台','房间'][i],x+w/2,378,18,i===1?gold:ice,'center');
      c.restore();
    });
    text(c,'赛题模型空间分组示意',32,115,17,quiet);
  }
  function project(center,x,y,scale,yaw=.49,tilt=.27){
    const cy=Math.cos(yaw),sy=Math.sin(yaw),ce=Math.cos(tilt),se=Math.sin(tilt);
    function map(v){
      const a=v[0]-center[0],b=v[1]-center[1],z=v[2]-center[2],depth=sy*a-cy*b;
      return [x+scale*(cy*a+sy*b),y-scale*(ce*z-se*depth),depth*ce+z*se];
    }
    map.direction=[sy*ce,-cy*ce,se];return map;
  }
  function corners(lo,side){return Array.from({length:8},(_,i)=>lo.map((v,k)=>v+((i>>k)&1)*side));}
  function cube(c,cam,lo,side,color,alpha=1,filled=false) {
    const pts=corners(lo,side).map(cam);c.save();c.globalAlpha*=alpha;
    if(filled) {
      for(const k of [1,2,5]){
        line(c,facesOfBox[k].map(i=>pts[i]),null,0,true,k===1?'#527277':k===2?'#36575e':'#264950');
      }
    }
    c.strokeStyle=color;c.lineWidth=filled?.5:.9;c.beginPath();
    for(const [i,j] of sides){c.moveTo(pts[i][0],pts[i][1]);c.lineTo(pts[j][0],pts[j][1]);}
    c.stroke();c.restore();
  }
  function lower(key,depth,id) {
    const [x,y,z]=D.paths[id].origin, pitch=D.paths[id].root/2**depth;
    let a=0,b=0,c=0;
    for(let j=0;j<depth;j++){
      a+=((key>>(3*j))&1)*2**j;b+=((key>>(3*j+1))&1)*2**j;c+=((key>>(3*j+2))&1)*2**j;
    }
    return [x+a*pitch,y+b*pitch,z+c*pitch];
  }
  const models=D.models.map((m)=>{
    const verts=[];for(let i=0;i<m.v.length;i+=3)verts.push(m.v.slice(i,i+3));
    const tris=[];
    for(let i=0;i<m.f.length;i+=3){
      const ids=m.f.slice(i,i+3),[a,b,c]=ids.map(q=>verts[q]);
      const u=b.map((n,k)=>n-a[k]), v=c.map((n,k)=>n-a[k]);
      const n=[u[1]*v[2]-u[2]*v[1],u[2]*v[0]-u[0]*v[2],u[0]*v[1]-u[1]*v[0]];
      const l=Math.hypot(...n)||1;tris.push({ids,n:n.map(x=>x/l)});
    }
    const center=zero.map((_,k)=>(Math.max(...verts.map(v=>v[k]))+Math.min(...verts.map(v=>v[k])))/2);
    return {verts,tris,center};
  });
  const colors=[[130,165,171],[226,155,94],[122,189,181],[158,162,203],[112,167,165],[108,162,162],[106,158,160],[87,111,117]];
  function mesh(c,cam,spread,fade,emphasis=0){
    const result=[];
    models.forEach(({verts,tris,center},i)=>{
      const offset=[0,0,0];
      if(i>0&&i<7){const dx=center[0]-.65,dy=center[1]-.25,norm=Math.hypot(dx,dy)||1;
        const d=(i<4?.46:.64)*spread;offset[0]=dx*d/norm;offset[1]=dy*d/norm;offset[2]=i<4?-.29*spread:0;}
      const projected=verts.map(v=>cam(v.map((t,k)=>t+offset[k])));
      for(const face of tris){
        const N=face.n,V=cam.direction;if(N[0]*V[0]+N[1]*V[1]+N[2]*V[2]<=.0001)continue;
        const pts=face.ids.map(j=>projected[j]);
        const z=pts.reduce((s,v)=>s+v[2],0)/3;
        const shade=.57+.43*Math.max(0,-.26*N[0]-.65*N[1]+.68*N[2]);
        const tint=(i>0&&i<7)?emphasis:1;
        const col=colors[0].map((n,k)=>Math.round(mix(n,colors[i][k],tint)*shade));
        result.push([z,pts,'rgb('+col.join(',')+')',(i===0||i>=4&&i<=6)?fade:1]);
      }
    });
    result.sort((a,b)=>a[0]-b[0]);
    // Opaque meshes close triangle edges without a web of false gaps. Ghosting draws outlines only.
    for(const [,pts,col,opacity] of result){
      if(opacity<.1)continue;
      c.globalAlpha=opacity;line(c,pts,col,.7,true,col);
    }
    c.globalAlpha=1;
  }
  function wingInspector(c,p) {
    const t=ease(p,.33,.375)*(1-ease(p,.453,.48));if(t<=0)return;
    c.save();c.globalAlpha=t;
    c.fillStyle='#101e25f3';c.fillRect(404,148,247,230);
    c.strokeStyle='#527174';c.strokeRect(404,148,247,230);
    text(c,'翼根  /  一个边界格',420,174,17);
    const center=D.wing.lo.map(v=>v+.1),local=project(center,479,252,335,.68,.39);
    cube(c,local,D.wing.lo,.2,'#89aaa8',.8);
    const patches=D.wing.patches;
    patches.forEach((patch,i)=>line(c,patch.map(local),i?ice:gold,1.4,true,i?'#76b2ac80':'#c7935f60'));
    const shared=patches[0].filter(pt=>patches[1].some(other=>pt.every((x,k)=>Math.abs(x-other[k])<1e-7)));
    if(shared.length===2){
      const focus=xyz(shared[0],shared[1],.48),touch=local(focus);
      line(c,[touch,[530,244],[546,236]],'#a3b6ae',1);
      const close=project(focus,588,249,5100,.35,1.07);
      c.save();c.beginPath();c.rect(547,207,84,83);c.clip();c.fillStyle='#14292d';c.fillRect(547,207,84,83);
      patches.forEach((patch,i)=>line(c,patch.map(close),null,0,true,i?'#91bcbc':'#c99665'));
      line(c,shared.map(close),'#ffecd0',1.1);c.restore();c.strokeStyle='#607f80';c.strokeRect(547,207,84,83);
    }
    text(c,'#1201 翼面',420,328,15,gold);
    text(c,'#506 箭体面',526,328,15,ice);
    text(c,'沿共享边核对根环',420,355,14,gray);
    c.restore();
  }
  const upper=D.upper.map(key=>lower(key,5,'B001'));
  const levels=D.pairs.map(pair=>['B001','B002'].map(part=>pair.cut[part].map((keys,i)=>keys.map(key=>lower(key,5+i,part)))));
  function modelView(c,p) {
    const start=ease(p,.32,.37), zoom=ease(p,.61,.76);
    const spread=ease(p,.445,.565)*(1-ease(p,.595,.67));
    const cam=project(xyz([.38,.1,2.68],[.25,.01,1.38],zoom),mix(286,326,zoom),mix(275,231,zoom),
      mix(67,125,zoom),mix(.50,.24,zoom),mix(.23,.58,zoom));
    c.save();c.beginPath();c.rect(16,66,642,404);c.clip();
    mesh(c,cam,spread,1-ease(p,.65,.73),start);
    if(p>=.343 && p<.465){
      const midpoint=D.wing.loop[0],a=cam(midpoint);
      line(c,D.wing.loop.map(cam),gold,2,true);
      cube(c,cam,D.wing.lo,.2,gold,.86);
      line(c,[a,[391,a[1]-12],[405,251]],'#bd9b78',1);
    }
    const cells=ease(p,.635,.725);
    if(cells>0){
      const sorted=upper.map(lo=>[cam(lo)[2],lo]).sort((a,b)=>a[0]-b[0]);
      for(const [,lo] of sorted){
        const pt=cam(lo);if(pt[1]<39||pt[1]>463)continue;
        cube(c,cam,lo,.2,'#9ab8b5',.72*cells,true);
      }
      const ab=ease(p,.704,.755), bc=ease(p,.777,.831);
      const weights=[1-ab,ab-bc,bc], idx=p<.73?0:p<.806?1:2;
      D.pairs.forEach((pair,j)=>{
        for(let stage=0;stage<3;stage++) {
          if(weights[stage]<=0)continue;
          for(let part=0;part<2;part++){
            const size=[.2,.1,.05][stage];
            for(const a of levels[j][part][stage]) {
              // A platform section at Z=.300 is shown through the translucent top plate.
              cube(c,cam,a,size,pairColors[j],.74*cells*weights[stage]);
            }
          }
        }
        const pos=loop=>loop.reduce((sum,pt)=>[sum[0]+pt[0]/loop.length,sum[1]+pt[1]/loop.length],[0,0]);
        const pin=cam([...pos(pair.pin),1.2]),rim=cam([...pos(pair.rim),.30]);
        if(p>.793){
          const alpha=ease(p,.795+j*.018,.855+j*.018);
          c.save();c.globalAlpha=alpha*.85; c.setLineDash([3,4]);line(c,[pin,rim],pairColors[j],1.4);c.restore();
          dot(c,rim[0],rim[1],pairColors[j],2.6);
          text(c,String(j+1),pin[0]+8,pin[1]-6,15,pairColors[j]);
          line(c,pair.rim.map(pt=>cam([...pt,.600000024])),pairColors[j],1.7,true);
        }
      });
      text(c,'箭体  200 mm',37,114,17,ice);
      text(c,'接口  '+[200,100,50][idx]+' mm',37,139,18,gold);
    }
    c.restore();wingInspector(c,p);
  }
  // Source-face and leaf addresses are part-local. All geometry below is in AnGrid world metres.
  // B001: pin-refinement.js. B002: main/4 of the slice replay, platform-leaf.json.
  const leafWitnesses=[
    {part:'B001 · 插脚 1',face:1253,key:1713,tone:gold,fill:'#bd845b70',lo:[.15,0,1.2],
      patch:[[.15,.039352696,1.2],[.2,.0287248694,1.2],[.2,.0287248694,1.25],[.15,.039352696,1.25]],
      normal:[-.2079116634,-.9781476066,0]},
    {part:'B002 · 对应槽壁',face:32,key:16073,tone:ice,fill:'#639e9d78',lo:[-.35,-.30,.30],
      patch:[[-.3384321669,-.30,.30],[-.30,-.2795652569,.30],[-.30,-.2795652569,.35],[-.3384321669,-.30,.35]],
      normal:[.4694715171,-.8829476171,0]}
  ];
  function leaf(c,p){
    const gain=ease(p,.881,.926);if(!gain)return;
    const scene=project([.25,.01,1.38],326,231,125,.24,.58);
    const vector=(v,decimals)=>'('+v.map(value=>value.toFixed(decimals)).join(', ')+')';
    c.save();c.globalAlpha=gain;c.fillStyle='#101d24';c.fillRect(16,65,642,405);
    line(c,[[23,76],[650,76]],'#527174',1);
    text(c,'叶格边长 50 mm',39,102,20);
    text(c,'AnGrid 世界坐标 · Z 向上',631,102,16,gray,'right');
    line(c,[[336,131],[336,437]],'#395058');
    leafWitnesses.forEach((leaf,i)=>{
      const x=39+i*314,center=leaf.lo.map(v=>v+.025),from=scene(center);
      const local=project(center,mix(from[0],x+133,gain),mix(from[1],254,gain),mix(125,1830,gain),.50,.29);
      text(c,leaf.part+'   #'+leaf.face,x,144,21,leaf.tone);
      text(c,'D7 / Morton '+leaf.key,x,174,16,gray);
      cube(c,local,leaf.lo,.05,'#a4c7c5');
      line(c,leaf.patch.map(local),leaf.tone,2,true,leaf.fill);
      for(const vertex of leaf.patch){const [u,v]=local(vertex);dot(c,u,v,leaf.tone,2.3);}
      const [u,v]=local(leaf.patch[0]);dot(c,u,v,'#fff3db',4);text(c,'P',u-9,v+10,15,'#fff3db','right');
      const mid=center.map((_,k)=>leaf.patch.reduce((a,pt)=>a+pt[k]/4,0));
      const tip=local(mid.map((v,k)=>v+.023*leaf.normal[k]));
      const base=local(mid);line(c,[base,tip],leaf.tone,1.8);
      const theta=Math.atan2(tip[1]-base[1],tip[0]-base[0]);
      line(c,[[tip[0]-7*Math.cos(theta-.48),tip[1]-7*Math.sin(theta-.48)],tip,
        [tip[0]-7*Math.cos(theta+.48),tip[1]-7*Math.sin(theta+.48)]],leaf.tone,1.7);
      text(c,'n',tip[0]+5,tip[1]+6,15,leaf.tone);
      text(c,'顶点 P · 世界坐标（m）',x,329,15,gray);
      text(c,vector(leaf.patch[0],6),x,354,17,ink);
      text(c,'单位法线 n',x,391,15,gray);
      text(c,vector(leaf.normal,6),x,415,17,leaf.tone);
    });
    c.restore();
  }
  function hud(c,p) {
    line(c,[[678,49],[678,475]],'#526c7070');
    const coarse=p<.32, features=p>=.64, scale=p<.73?'200 mm':p<.806?'100 mm':'50 mm';
    text(c,coarse?'对象选区':features?'接口八叉树':'部件树',708,101,23,ice);
    const node=(x,y,label,color=gray,size=16)=>{dot(c,x,y,color);text(c,label,x+12,y,size,color);};
    if(coarse){
      node(716,170,'赛题模型',ink,19);
      ['球与方体','火箭与平台','房间'].forEach((name,i)=>{
        const y=230+i*60,tone=i===1&&p>.055?gold:gray;
        line(c,[[716,178],[716,y],[744,y]],tone);node(746,y,name,tone,18);
      });
      text(c,'按问题保留相关区域',706,430,16,gray);return;
    }
    if(!features){
      node(716,153,'B001  火箭',ink,19);
      const nodes=[['主体',1],['尾翼',3],['插脚',3]];
      nodes.forEach(([name,count],i)=>{
        const y=216+i*62;const active=(i===1&&p<.48)||(i===2&&p>=.48);
        const tint=active?gold:ice;
        line(c,[[716,157],[716,y],[742,y]],'#607d80');node(744,y,name,tint,17);
        for(let k=0;k<count;k++){
          const cy=y+(k-(count-1)/2)*13;line(c,[[803,y],[820,cy],[836,cy]],tint,.8);dot(c,839,cy,tint,2.8);
        }
      });
      text(c,p<.469?'翼根 · 12 条共享边':'1 主体 + 3 翼 + 3 脚',706,430,17,gold);return;
    }
    node(716,151,'三个对接口',ink,19);
    for(let j=0;j<3;j++){
      const y=214+j*54,tone=pairColors[j];line(c,[[716,158],[716,y],[740,y]],'#628084');
      node(743,y,'插脚 '+(j+1),tone);line(c,[[813,y],[836,y]],tone);text(c,'对应槽',846,y,15,tone);
    }
    line(c,[[743,219],[743,373],[765,373]],'#98b1ae');
    node(767,373,p>.9?'叶格 · #1253':scale,p>.88?gold:ice,17);
    // B002 local Z = 0.300 m, the same section across the three recorded passes.
    const openings = p<.73?0:p<.806?2:3;
    text(c,'平台截面  Z = 0.300 m',706,425,16,gray);
    text(c,'识别到 '+openings+' 处封闭空区',706,452,18,gold);
  }
  window.drawFeatureStory=(c,w,h,p)=>{
    c.save();const s=Math.min(w/960,h/540);c.translate((w-960*s)/2,(h-540*s)/2);c.scale(s,s);
    c.lineJoin='round';c.lineCap='round';
    const title=p<.18?'递归选取赛题模型':p<.32?'第十题工程回放':p<.465?'先查翼根的相邻面':p<.635?'沿六个根环拆出七件':p<.89?'保留箭体粗格，细读三组接口':'从叶格读取表面';
    text(c,title,28,38,25);
    if(p<.32)items(c,p);
    else {modelView(c,p);leaf(c,p);}
    hud(c,p);c.restore();
  };
})();
