// The example uses B002-platform-recursive.angrid, main steps 2–4, and its D7/M16073 surface readback.
// Public operation names follow angrid/protocol/tools.py and angrid/transport/mcp.py.
(() => {
  const palette = {
    text:'#e5eeeb', note:'#acc7c2', quiet:'#81a09f', wire:'#4c6a6d',
    blue:'#a3d6d0', gold:'#ffd09c', amber:'#956d4b', panel:'#17272d'
  };
  const sans='"Field Sans","Microsoft YaHei",sans-serif', mono='Consolas,monospace';
  const stages = [
    ['遍历','已有的树枝通向哪个边界格？','geometry-observe-cells',
      '第 4 步 · 从 200 mm 的格子往下查','叶格地址 D7 / M16073，状态为边界'],
    ['细化','这个边界格还能区分出哪些空间？','geometry-refine-region',
      '第 3 步 · D6 / M2009，边长 100 mm','第 4 步 · 8 个 50 mm 子格，6 实、2 边界'],
    ['裁面','源三角面的哪一部分落在这个格里？','geometry-read-cell-surface',
      '第 4 步 · 50 mm 叶格与源三角面 #32','1 个四边形 · 顶点及源面单位法线']
  ];
  const pathAddresses = [251,2009,16073];
  // Stored octant states for D6/M2009 in step 4. Bits go x, y, z (low to high).
  const boundaryOctants = new Set([1,5]);
  const leafOrigin = [-.35,-.30,.30];
  const width = .05;
  const sourceTriangle = [[-.4570479393,-.3630691171,.6000000238],[-.4570479393,-.3630691171,.1700000018],[-.1851000637,-.2184718847,.1700000018]];
  const patch = [[-.3384321669,-.30,.30],[-.30,-.2795652569,.30],[-.30,-.2795652569,.35],[-.3384321669,-.30,.35]];
  const corners = Array.from({length:8},(_,i)=>[i&1,(i>>1)&1,(i>>2)&1]);
  const edges = corners.flatMap((_,i)=>[1,2,4].filter(bit=>!(i&bit)).map(bit=>[i,i|bit]));
  const visFaces = [[1,3,7,5],[2,6,7,3],[4,5,7,6]];
  function ease(value,from,to) {
    const n=Math.max(0,Math.min(1,(value-from)/(to-from)));
    return n*n*(3-2*n);
  }
  function label(ctx,text,x,y,size,color=palette.text,font=sans) {
    ctx.fillStyle=color;ctx.font=size+'px '+font;
    ctx.textAlign='left';ctx.textBaseline='middle';ctx.fillText(text,x,y);
  }
  function line(ctx,points,color,width=1,fill) {
    ctx.beginPath();ctx.moveTo(...points[0]);
    for (const point of points.slice(1)) ctx.lineTo(...point);
    if(fill){ctx.closePath();ctx.fillStyle=fill;ctx.fill();}
    ctx.strokeStyle=color;ctx.lineWidth=width;ctx.stroke();
  }
  function arrow(ctx,x1,y1,x2,y2,color) {
    line(ctx,[[x1,y1],[x2,y2]],color,1.5);
    const a=Math.atan2(y2-y1,x2-x1), dx=Math.cos(a), dy=Math.sin(a);
    line(ctx,[[x2-6*dx+3*dy,y2-6*dy-3*dx],[x2,y2],[x2-6*dx-3*dy,y2-6*dy+3*dx]],color,1.5);
  }
  function dot(ctx,x,y,r,ink) {
    ctx.beginPath();ctx.arc(x,y,r,0,2*Math.PI);ctx.fillStyle=ink;ctx.fill();
  }
  function iso([x,y,z]) {
    return [.83*x-.62*y,.30*x+.40*y-.90*z];
  }
  function placedCube(origin,size) {
    return corners.map(c=>c.map((v,k)=>origin[k]+v*size));
  }
  function projector(points,left,top,w,h) {
    const flat=points.map(iso);
    const xs=flat.map(p=>p[0]), ys=flat.map(p=>p[1]);
    const minX=Math.min(...xs),maxX=Math.max(...xs),minY=Math.min(...ys),maxY=Math.max(...ys);
    const s=Math.min(w/(maxX-minX),h/(maxY-minY));
    return point=>{
      const [xx,yy]=iso(point);
      return [left+w/2+(xx-(minX+maxX)/2)*s,top+h/2+(yy-(minY+maxY)/2)*s];
    };
  }
  function cube(ctx,points,project,stroke,fill) {
    const xy=points.map(project);
    if(fill) for(const face of visFaces) line(ctx,face.map(i=>xy[i]),stroke,.9,fill);
    for(const [a,b] of edges) line(ctx,[xy[a],xy[b]],stroke,1.35);
  }
  function traversal(ctx,p) {
    const branchX=[76,211,354], branchY=[239,220,272];
    for(let level=1;level<=2;level++){
      const from=[branchX[level-1],branchY[level-1]];
      const progress=ease(p,level===1?.005:.040,level===1?.04:.077);
      for(let i=0;i<8;i++){
        const active=i===1;
        const y=branchY[level]+(i-1)*13;
        const end=[branchX[level]-(active?0:11),y], bend=from[0]+43;
        line(ctx,[from,[bend,from[1]],[bend,y],end],active?palette.gold:palette.wire,active?2:1);
        dot(ctx,end[0],end[1],active?4:2,active?palette.gold:palette.wire);
      }
      const to=[branchX[level],branchY[level]],bend=from[0]+43;
      const vertical=Math.abs(to[1]-from[1]),distance=progress*(to[0]-from[0]+vertical);
      const afterBend=Math.max(0,distance-43);
      const x=from[0]+Math.min(43,distance)+Math.max(0,afterBend-vertical);
      const y=from[1]+Math.sign(to[1]-from[1])*Math.min(afterBend,vertical);
      dot(ctx,x,y,4,palette.gold);
    }
    dot(ctx,branchX[0],branchY[0],5,palette.blue);
    ['200 mm','100 mm','50 mm'].forEach((text,i)=>{
      label(ctx,text,branchX[i]-36,151,21,i===2?palette.gold:palette.note,mono);
      label(ctx,'M'+pathAddresses[i],branchX[i]-33,391,17,palette.note,mono);
    });
  }
  function subdivision(ctx,p) {
    const split=ease(p,.115,.168);
    const parent=placedCube([0,0,0],1);
    const project=projector(parent,105,124,270,253);
    cube(ctx,parent,project,palette.wire,'rgba(77,119,121,.12)');
    const half=.5;
    ctx.save();ctx.globalAlpha=split;
    const byDepth=[0,1,2,4,3,5,6,7];
    for (const n of byDepth) {
      const boundary=boundaryOctants.has(n);
      const origin=corners[n].map(v=>v*half);
      cube(ctx,placedCube(origin,half),project,boundary?'#b08966':'#698c8d',boundary?'rgba(230,171,102,.15)':'rgba(95,139,140,.075)');
    }
    cube(ctx,placedCube([.5,0,0],.5),project,palette.gold);
    ctx.restore();
    label(ctx,'D6 / M2009',80,406,17,palette.note,mono);
    arrow(ctx,202,405,247,405,palette.wire);
    label(ctx,'D7 / M16073',259,406,17,palette.gold,mono);
  }
  function clipping(ctx,p) {
    const box=placedCube(leafOrigin,width);
    const wide=projector([...sourceTriangle,...box],42,152,165,213);
    line(ctx,sourceTriangle.map(wide),'#7da7a4',1.2,'rgba(106,159,156,.23)');
    cube(ctx,box,wide,palette.gold);
    const zoom=projector(box,251,158,165,185);
    cube(ctx,box,zoom,palette.wire,'rgba(90,152,151,.10)');
    const visible=ease(p,.213,.245);
    ctx.save();ctx.globalAlpha=visible;
    line(ctx,patch.map(zoom),palette.gold,2,'rgba(242,181,108,.37)');
    for (const vertex of patch) dot(ctx,...zoom(vertex),2.7,palette.gold);
    ctx.restore();
    arrow(ctx,205,257,239,257,palette.wire);
    label(ctx,'槽壁源面 #32',50,402,17,palette.note);
    label(ctx,'格内四边形',286,402,17,palette.gold);
  }
  function atoms(ctx,p) {
    const index=p<.10?0:p<.21?1:2;
    const [verb,question,tool,input,output]=stages[index];
    label(ctx,'B002  ·  1 号槽壁',44,46,19,palette.blue);
    label(ctx,verb,43,88,32);
    label(ctx,question,166,89,24);
    [traversal,subdivision,clipping][index](ctx,p);
    line(ctx,[[461,137],[461,419]],palette.wire);
    label(ctx,'输入',487,165,17,palette.quiet);
    label(ctx,input,487,204,19);
    arrow(ctx,498,238,498,265,palette.amber);
    label(ctx,'返回',487,302,17,palette.quiet);
    label(ctx,output,487,343,19,palette.gold);
    line(ctx,[[43,446],[915,446]],palette.wire);
    label(ctx,tool,44,477,21,palette.blue,mono);
    const foot=['读回第 4 步已存在的节点，沿同一条分支查找。',
      '局部重算后写入新版本，子格各自按源面证据分类。',
      '源三角形与格盒相交，交点仍位于源面的平面上。'];
    label(ctx,foot[index],44,507,16,palette.note);
  }
  const layers=[
    {name:'复合工具',summary:'取两件截面、配准、检验轮廓',id:'geometry-match-section-contours'},
    {name:'基础工具',summary:'用一个平面求闭合截面',id:'geometry-measure-section'},
    {name:'原子操作',summary:'遍历格子 · 细化边界 · 裁剪源面',id:'geometry-read-cell-surface'}
  ];
  function toolsView(ctx,p){
    const stage=p<.62?0:p<.80?1:2;
    label(ctx,'同一套几何能力，三个调用粒度',43,54,29);
    const rows=[153,271,389];
    label(ctx,'Skill',47,170,27,palette.text,mono);
    label(ctx,'选工具与判据',45,201,15,palette.note);
    arrow(ctx,73,223,73,247,palette.wire);
    label(ctx,'AI',49,274,37,palette.text,mono);
    arrow(ctx,103,270,151,270,palette.blue);
    label(ctx,'MCP',169,271,30,palette.text,mono);
    label(ctx,'call_tool',154,302,17,palette.note,mono);
    line(ctx,[[234,270],[274,270],[274,rows[0]],[274,rows[2]]],palette.wire);
    rows.forEach((y,i)=>{
      const active=stage===i;
      const color=active?palette.gold:palette.blue;
      arrow(ctx,274,y,322,y,active?palette.gold:palette.wire);
      line(ctx,[[331,y-33],[331,y+44]],color,active?3:1.4);
      label(ctx,layers[i].name,355,y-18,25,color);
      label(ctx,layers[i].summary,493,y-17,18,palette.text);
      label(ctx,layers[i].id,356,y+22,19,active?palette.gold:palette.note,mono);
      if(i<2) arrow(ctx,858,y+31,858,rows[i+1]-42,palette.blue);
    });
    label(ctx,'依赖',875,213,16,palette.note);
    label(ctx,'依赖',875,331,16,palette.note);
    line(ctx,[[43,451],[918,451]],palette.wire);
    const facts=[
      ['一次调用取两个水平截面，先求姿态，再验证整圈轮廓。','第十题索引实验用两个插脚高度分别复核。'],
      ['切平面筛出关联面，三角形求交生成线段，线段拼成闭环。','AI 可直接取闭环，自己编排后续投影。'],
      ['AI 可指定叶格地址，读取几何内核裁出的面片。','诊断入口须显式开启。局部重算使用 full 模式。']
    ];
    label(ctx,facts[stage][0],43,479,20,palette.text);
    label(ctx,facts[stage][1],43,509,16,palette.note);
  }
  window.drawArchitecture=(ctx,w,h,progress)=>{
    const p=Math.max(0,Math.min(1,progress));
    const s=Math.min(w/960,h/540);
    ctx.save();ctx.translate((w-960*s)/2,(h-540*s)/2);ctx.scale(s,s);
    ctx.lineJoin='round';ctx.lineCap='round';
    if(p<.39) atoms(ctx,p);else toolsView(ctx,p);
    ctx.restore();
  };
})();
