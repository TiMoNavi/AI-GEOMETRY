// Two seekable shots share a single graph. Dependency arrows point toward the capability they build.
// The pin vertices are the B001 insertion_pin_1 side-wall corners in AnGrid world metres.
// project_surface projects triangles before union; equal cross sections are an exact
// footprint illustration for this constant-section pin, not a log of six API calls.
(() => {
  const c = {white:'#e5eee9', muted:'#abc1bd', cyan:'#9bd5cf', gold:'#ffd3a1',
    soft:'#739c9e', stroke:'#446569', fill:'#14262d', base:'#1d343a'};
  const sans='"Field Sans","Microsoft YaHei",sans-serif';
  const mono='Consolas,"Courier New",monospace';
  const clamp = v => Math.max(0,Math.min(1,v));
  function ease(v,a,b) { const t=clamp((v-a)/(b-a)); return t*t*(3-2*t); }
  const mix=(a,b,t)=>a+(b-a)*t;
  function text(g,s,x,y,size,color=c.white,align='center',font=sans) {
    g.fillStyle=color;g.font=size+'px '+font;g.textAlign=align;g.textBaseline='middle';g.fillText(s,x,y);
  }
  function line(g,points,stroke,width=1,fill=null) {
    g.beginPath();g.moveTo(...points[0]);for (const q of points.slice(1)) g.lineTo(...q);
    if(fill){g.closePath();g.fillStyle=fill;g.fill();}
    if(stroke){g.strokeStyle=stroke;g.lineWidth=width;g.stroke();}
  }
  function dot(g,x,y,r,color) {
    g.fillStyle=color;g.beginPath();g.arc(x,y,r,0,2*Math.PI);g.fill();
  }
  function softLine(g,points,tone,t=1,pulse=-1,dashed=false) {
    if(t<=0)return;
    g.save();g.globalAlpha*=t;
    if(dashed)g.setLineDash([4,5]);
    line(g,points,tone,1.3);g.setLineDash([]);
    const end=points.at(-1), prev=points.at(-2);
    const a=Math.atan2(end[1]-prev[1],end[0]-prev[0]);
    line(g,[[end[0]-7*Math.cos(a-.47),end[1]-7*Math.sin(a-.47)],end,
      [end[0]-7*Math.cos(a+.47),end[1]-7*Math.sin(a+.47)]],tone,1.3);
    if(pulse>=0 && pulse<=1){
      const lengths=points.slice(1).map((p,i)=>Math.hypot(p[0]-points[i][0],p[1]-points[i][1]));
      let distance=lengths.reduce((u,v)=>u+v,0)*pulse;
      for(let i=0;i<lengths.length;i++){
        if(distance<=lengths[i]||i===lengths.length-1) {
          const k=lengths[i]?distance/lengths[i]:0;
          dot(g,mix(points[i][0],points[i+1][0],k),mix(points[i][1],points[i+1][1],k),3.8,c.gold);
          break;
        }
        distance-=lengths[i];
      }
    }
    g.restore();
  }
  const nodes={
    tree:{x:245,y:421,w:261,h:63,title:'部件八叉树',sub:'边界格关联模型三角面'},
    walk:{x:79,y:299,w:135,h:64,title:'遍历',sub:'找相关格'},
    refine:{x:235,y:299,w:136,h:64,title:'细化',sub:'局部八分'},
    clip:{x:394,y:299,w:139,h:64,title:'裁面',sub:'取格内面片'},
    calc:{x:594,y:299,w:188,h:64,title:'几何计算',sub:'求交、投影、匹配'},
    basic:{x:195,y:159,w:233,h:69,title:'公开的基础工具',sub:'选区、局部细化、读面片'},
    tools:{x:501,y:159,w:267,h:69,title:'几何工具',sub:'截面、测距、对齐、配合'},
    mcp:{x:359,y:54,w:203,h:50,title:'MCP 工具接口'},
    skill:{x:584,y:48,w:152,h:56,title:'Skill',sub:'选工具与判据'},
    planner:{x:814,y:48,w:230,h:64,title:'规划导入 AI',sub:'读题面与工程，列清单'},
    ai:{x:814,y:164,w:230,h:64,title:'解题 AI',sub:'调用工具，提交工程步骤'},
    verifier:{x:814,y:291,w:230,h:68,title:'复核 AI（防假成功）',sub:'对照原题，独立核验'}
  };
  const routes=[
    ['tree','walk',[[172,389],[172,365],[79,365],[79,333]]],
    ['tree','refine',[[235,389],[235,333]]],
    ['tree','clip',[[318,389],[318,365],[394,365],[394,333]]],
    ['walk','basic',[[79,266],[79,227],[133,227],[133,196]]],
    ['refine','basic',[[235,266],[235,196]]],
    ['clip','basic',[[374,266],[374,240],[273,240],[273,196]]],
    ['walk','tools',[[31,266],[31,215],[346,215],[346,159],[365,159]]],
    ['calc','tools',[[594,266],[594,196]]],
    ['basic','mcp',[[195,123],[195,98],[316,98],[316,81]]],
    ['tools','mcp',[[501,123],[501,117],[407,117],[407,81]]],
    ['planner','ai',[[814,81],[814,131]]],
    ['skill','ai',[[584,77],[584,97],[736,97],[736,131]]],
    ['ai','mcp',[[698,164],[671,164],[671,109],[478,109],[478,54],[462,54]]],
    ['ai','verifier',[[814,197],[814,256]]]
  ];
  function card(g,node,opacity,highlight,glass) {
    if(opacity<=0)return;
    const {x,y,w,h,title,sub}=node,l=x-w/2,t=y-h/2;
    g.save();g.globalAlpha*=opacity;g.translate(0,(1-opacity)*7);
    const fill=g.createLinearGradient(l,t,l,t+h);
    fill.addColorStop(0,highlight?'#39423d':c.base);fill.addColorStop(1,highlight?'#253236':c.fill);
    g.globalAlpha*=1-.55*glass;g.fillStyle=fill;g.fillRect(l,t,w,h);g.globalAlpha/=1-.55*glass;
    g.lineWidth=highlight?1.8:1.15;g.strokeStyle=highlight?c.gold:'#537c80';g.strokeRect(l,t,w,h);
    line(g,[[l+1,t+11],[l+1,t+1],[l+16,t+1]],highlight?c.gold:c.cyan,1.6);
    text(g,title,x,sub?y-12:y,sub?24:25,highlight?c.gold:c.white);
    if(sub)text(g,sub,x,y+15,17,c.muted);
    g.restore();
  }
  const enter={tree:[-.12,-.01],walk:[.035,.11],refine:[.105,.18],clip:[.175,.25],
    calc:[.24,.32],basic:[.29,.37],tools:[.32,.40]};
  function diagram(g,build,access=null) {
    const opacity={};
    for(const [id,times] of Object.entries(enter))opacity[id]=ease(build,...times);
    for(const [id,range] of [['mcp',[.065,.18]],['skill',[.10,.21]],['planner',[.13,.24]],
      ['ai',[.18,.28]],['verifier',[.22,.32]]]){
      opacity[id]=access===null?0:ease(access,...range);
    }
    const assembling=access===null;
    const atom=build<.12?'walk':build<.193?'refine':build<.275?'clip':null;
    const selecting=access!==null && access>=.30 && access<.52;
    const chaining=access!==null && access>=.52 && access<.73;
    const reading=access!==null && access>=.73 && access<.81;
    const planning=access!==null && access>=.81 && access<.85;
    const solving=access!==null && access>=.85 && access<.89;
    const verifying=access!==null && access>=.89;
    const scan=assembling && build>=.50;
    for(const [source,target,path] of routes){
      let active=false,pulse=-1;
      if(assembling){
        active=source==='tree'&&target===atom || scan&&['walk','calc'].includes(source)&&target==='tools';
        if(build>=.29&&build<=.45&&target==='basic')pulse=(build-.29)/.16;
      }else if(planning && source==='planner'){active=true;pulse=(access-.81)/.04;}
      else if(solving && (source==='skill' || source==='ai' && target==='mcp')){active=true;pulse=(access-.85)/.04;}
      else if(verifying && target==='verifier'){active=true;pulse=(access-.89)/.075;}
      else if(selecting&&source==='ai'&&target==='mcp'){active=true;pulse=(access-.30)/.21;}
      else if(selecting&&source==='tools'&&target==='mcp'){active=true;pulse=1-(access-.30)/.21;}
      else if(chaining && source==='calc' && target==='tools'){active=true;pulse=(access-.52)/.21;}
      else if(reading && (target==='basic'||source==='tree'))active=true;
      softLine(g,path,active?c.gold:c.soft,Math.min(opacity[source],opacity[target]),pulse,source==='skill');
    }
    for(const [id,n] of Object.entries(nodes)){
      let active=assembling && (id===atom || scan&&['walk','clip','calc'].includes(id));
      if(selecting)active=['ai','mcp'].includes(id);
      if(chaining)active=id==='tools';
      if(reading)active=['tree','basic','mcp'].includes(id);
      if(planning)active=id==='planner';
      if(solving)active=['ai','mcp','skill'].includes(id);
      if(verifying)active=id==='verifier';
      card(g,n,opacity[id],active,0);
    }
    if(assembling&&build>.29){
      const op=ease(build,.29,.36)*(1-ease(build,.53,.58));
      g.save();g.globalAlpha*=op;
      g.fillStyle='#182c32';g.fillRect(457,210,122,28);
      text(g,build<.40?'切面高度':'轴向  /  Z',518,224,17,c.gold);
      g.restore();
    }
    if(chaining){
      const k=ease(access,.52,.73);
      const y=201; const positions=[[446,y],[504,y],[555,y]];
      text(g,'对齐',412,y,18,k<.5?c.gold:c.muted);
      softLine(g,positions,c.gold,1,k);
      text(g,'测距',586,y,18,k>.5?c.gold:c.muted);
    }
  }

  // All four XY coordinates are original B001/插脚1 vertices. Its vertical
  // side walls span world z = 1.10..1.50 m, and all interior sections coincide.
  const ring=[[.3214475214,.0029104054],[.0280032158,.0652839094],
    [.0695855618,.2609134316],[.3630298674,.1985399127]];
  const center=[.19551654,.131911915];
  const project=([x,y,z])=>[738+445*((x-center[0])*.875-(y-center[1])*.484),
    409+192*((x-center[0])*.484+(y-center[1])*.875)-271*(z-.60)];
  const at=(loop,z)=>loop.map(([x,y])=>[x,y,z]);
  const square=(x,y,e)=>[[x,y],[x+e,y],[x+e,y+e],[x,y+e]];
  function modelPath(g,points,fill,stroke,width=1){
    const pts=points.map(project);
    line(g,[...pts,pts[0]],stroke,width,fill);
  }
  function sectionStage(g,p) {
    g.save();
    const floor=.60;
    const scan=ease(p,.50,.90), planeZ=1.495-.39*scan;
    const landing=ease(p,.55,.90);
    const grid=square(center[0]-.245,center[1]-.245,.49);
    modelPath(g,at(grid,floor),'rgba(65,97,99,.18)','#456569');
    for(let i=1;i<8;i++){
      const z=.49*i/8,[x,y]=grid[0];
      line(g,[[x+z,y,floor],[x+z,y+.49,floor]].map(project),'#30474b');
      line(g,[[x,y+z,floor],[x+.49,y+z,floor]].map(project),'#30474b');
    }
    // The sides are drawn back to front, using their actual vertical extents.
    const sides=ring.map((a,i)=>[a,ring[(i+1)%ring.length]]);
    const depth=([x,y])=>x*.484+y*.875;
    sides.sort((a,b)=>depth(a[0])+depth(a[1])-depth(b[0])-depth(b[1]));
    const translucency=1-.48*landing;
    g.save();g.globalAlpha*=translucency;
    for(const [a,b] of sides){
      modelPath(g,[[...a,1.10],[...b,1.10],[...b,1.50],[...a,1.50]],'rgba(73,122,126,.23)','#64878b');
      line(g,[[...a,1.10],[...b,1.50]].map(project),'#416169',.85);
    }
    modelPath(g,at(ring,1.50),'rgba(150,202,195,.16)','#a8d0c9',1.15);
    g.restore();
    for(const xy of ring){
      g.save();g.setLineDash([3,5]);
      line(g,[[...xy,1.10],[...xy,floor]].map(project),'#5b8585',1);
      g.restore();
    }
    const zSamples=[1.46,1.40,1.34,1.28,1.22,1.16];
    let landed=0;
    for(const z of zSamples){
      const released=clamp((1.495-z)/.39);
      if(scan<released)continue;
      const travel=ease(scan,released,Math.min(.997,released+.19));
      if(travel>=.999)landed++;
      const height=mix(z,floor,travel);
      const isFloor=height<=floor+.003;
      modelPath(g,at(ring,height),isFloor?'rgba(255,192,122,.09)':'rgba(218,182,132,.15)',
        isFloor?'#e6bd8d':'#f4c58e',isFloor?1.5:1.7);
    }
    if(p>.44&&p<.945){
      g.save();g.globalAlpha*=ease(p,.44,.51)*(1-ease(p,.89,.945));
      modelPath(g,at(grid,planeZ),'rgba(122,208,207,.11)','#91cecc',1.3);
      modelPath(g,at(ring,planeZ),'rgba(199,232,217,.18)','#c6ece4',1.65);g.restore();
    }
    if(p>.90){
      const reveal=ease(p,.90,.98);
      g.save();g.globalAlpha*=reveal;
      modelPath(g,at(ring,.60),'rgba(242,179,113,.34)',c.gold,2.5);
      g.restore();
    }
    text(g,p<.90?'插脚 1 · 水平截面':'投影',567,81,25,p>.90?c.gold:c.white,'left');
    const message=p<.50?'沿 Z 轴取截面':p<.90?'Z = '+planeZ.toFixed(3)+' m':'截面区域并集   0.060 m²';
    text(g,message,567,112,17,c.cyan,'left');
    text(g,'台面  Z = 0.600 m',567,478,17,c.muted,'left');
    if(landed>0)text(g,'已叠合 '+landed+' 层',917,478,17,c.gold,'right');
    g.restore();
  }
  const addresses=[[26,.2,[.1,-.1,1.1]],[214,.1,[.1,0,1.2]],[1713,.05,[.15,0,1.2]]];
  function leafStage(g,p){
    const stage=p<.12?0:p<.195?1:2;
    const [id,size,origin]=addresses[stage];
    const pr=([x,y,z])=>[736+130*((x-.5)*.91-(y-.5)*.72),
      281+130*((x-.5)*.30+(y-.5)*.36-(z-.5)*.95)];
    const cube=(base,side,ink,fill)=>{
      const corners=Array.from({length:8},(_,i)=>pr(base.map((q,k)=>q+side*((i>>k)&1))));
      for(const ids of [[0,1,5,4],[1,3,7,5],[4,5,7,6]]){
        const pts=ids.map(i=>corners[i]);line(g,[...pts,pts[0]],ink,1.3,fill);
      }
    };
    cube([0,0,0],1,'#90c4c0','rgba(68,113,119,.13)');
    if(stage===0||stage===1){
      const child=addresses[stage+1][2].map((q,k)=>(q-origin[k])/size);
      if(stage===1)for(let i=0;i<8;i++)cube([i&1,(i>>1)&1,(i>>2)&1].map(v=>v/2),.5,'#497073','rgba(61,96,100,.025)');
      cube(child,.5,c.gold,'rgba(238,185,123,.18)');
    }else{
      const patch=[[.15,.039352696,1.2],[.2,.0287248694,1.2],[.2,.0287248694,1.25],[.15,.039352696,1.25]];
      const points=patch.map(v=>pr(v.map((q,k)=>(q-origin[k])/size)));
      line(g,[...points,points[0]],c.gold,2,'rgba(226,171,111,.39)');
      points.forEach(q=>dot(g,...q,3,c.gold));
    }
    text(g,['选相关格','把边界格分成八个','用格盒裁源面'][stage],567,82,25,c.white,'left');
    text(g,'B001  /  插脚 1',567,113,17,c.cyan,'left');
    text(g,['父格内定位子格','八个子格单独分类','源三角 #1253  →  格内四边形'][stage],735,424,19,c.white);
    text(g,'D'+(stage+5)+' / M'+id+'   '+Math.round(size*1000)+' mm',735,459,17,c.muted,'center',mono);
  }
  function layout(g,w,h,paint){
    const s=Math.min(w/960,h/540);
    g.save();g.translate((w-960*s)/2,(h-540*s)/2);g.scale(s,s);
    g.lineJoin='round';g.lineCap='round';paint();g.restore();
  }
  function halfDiagram(g,p){
    g.save();g.translate(15,57);g.scale(.748,.88);diagram(g,p);g.restore();
  }
  window.drawCompositionShot=(g,w,h,p)=>layout(g,w,h,()=>{
    halfDiagram(g,p);
    line(g,[[541,48],[541,488]],'#324c51',1.1);
    text(g,'从一格到一组几何工具',26,66,25,c.white,'left');
    const a=ease(p,.28,.40);
    if(a<1){g.save();g.globalAlpha*=1-a;leafStage(g,p);g.restore();}
    if(a>0){g.save();g.globalAlpha*=a;sectionStage(g,p);g.restore();}
    if(p>=.49){
      const opacity=ease(p,.49,.58);
      const sweep=(p-.54)/.32;
      softLine(g,[[324,350],[324,376],[535,376],[558,353],[579,353]],c.gold,opacity*.85,sweep);
      text(g,'沿 −Z',493,367,14,c.gold);
    }
  });
  window.drawAccessShot=(g,w,h,p)=>layout(g,w,h,()=>{
    const x=ease(p,0,.22);
    if(x<1){
      g.save();g.globalAlpha*=1-x;
      line(g,[[541,48],[541,488]],'#324c51');sectionStage(g,1);g.restore();
    }
    g.save();g.translate(mix(15,19,x),mix(57,58,x));g.scale(mix(.748,.973,x),mix(.88,.91,x));
    diagram(g,1,p);g.restore();
    text(g,p<.22?'从一格到一组几何工具':p<.51?'解题 AI 怎样调用工具':p<.73?'编排对齐与测距':p<.81?'解题 AI 可以访问的几何层级':
      p<.85?'规划导入 AI 对照题面列清单':p<.89?'解题 AI 把操作写进工程':'复核 AI 独立核验交付模型',
      26,31,22,c.white,'left');
  });
})();
