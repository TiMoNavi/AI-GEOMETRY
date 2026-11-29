// XY vertices from the three B001 cross sections and B002 opening loops, in AnGrid world metres.
// Source: outputs/task10-recursive-refinement/coarse-docked.json and AI_Geometry_Input.glb.
// The ordering here follows insertion_pin_1, insertion_pin_2, insertion_pin_3 in the source-face index.
(() => {
  const pins = [
    [[.321448,.002910],[.028003,.065284],[.069586,.260913],[.363030,.198540]],
    [[.940466,.510297],[.705711,.560196],[.741056,.726481],[.975811,.676582]],
    [[1.024486,-.248759],[.828856,-.207177],[.887071,.066705],[1.082701,.025122]]
  ];
  const openings = [
    [[-.457048,-.363069],[-.185100,-.218472],[-.087450,-.402125],[-.359398,-.546722]],
    [[-.241933,.425189],[-.022962,.541618],[.060604,.384453],[-.158367,.268024]],
    [[.429225,-.240661],[.294017,.013628],[.477671,.111278],[.612878,-.143011]]
  ];
  const plate = [[-1.8,-1.5],[1.8,-1.5],[1.8,1.5],[-1.8,1.5]];
  const pivot = [.664018631,.219757825];
  const shift = [-.633840432,-.233913658];
  const ease = (p,a,b) => {
    const u = Math.min(1, Math.max(0,(p-a)/(b-a)));
    return u*u*(3-2*u);
  };
  const atZ = (loop,z) => loop.map(([x,y]) => [x,y,z]);
  function trace(ctx,points,closed=true) {
    ctx.moveTo(...points[0]);
    for (const point of points.slice(1)) ctx.lineTo(...point);
    if (closed) ctx.closePath();
  }
  window.drawProjection = (ctx,w,h,p) => {
    ctx.save();
    const scale = Math.min(w/960,h/540);
    ctx.translate((w-960*scale)/2,(h-540*scale)/2);
    ctx.scale(scale,scale);
    const section = ease(p,0,.14);
    const descent = ease(p,.23,.39);
    const fit = ease(p,.83,.98);
    const ghost = 1-ease(p,.21,.46);
    const zCut = 1.5-.3*section;
    const zTrace = zCut + (.60-zCut)*descent;
    const tilt = .225*Math.PI, azimuth=.14*Math.PI, span=98;
    const project = ([x,y,z]) => [
      281+span*(x*Math.cos(azimuth)+y*Math.sin(azimuth)),
      282-span*((y*Math.cos(azimuth)-x*Math.sin(azimuth))*Math.sin(tilt)+(z-.3)*Math.cos(tilt))
    ];
    function words(value,x,y,size,color='#c2dad5',mono=false) {
      ctx.fillStyle=color;
      ctx.font=size+'px '+(mono?'Consolas,monospace':'"Field Sans","Microsoft YaHei",sans-serif');
      ctx.textAlign='left';ctx.textBaseline='alphabetic';ctx.fillText(value,x,y);
    }
    words('插脚截面与平台',40,45,24);
    words('斜视  /  世界 Z 向上',40,74,16,'#a2b9b7');
    function path(points,fill,stroke,width=1,closed=true) {
      ctx.beginPath();
      trace(ctx,points.map(project),closed);
      if (fill) {ctx.fillStyle=fill;ctx.fill();}
      if (stroke) {ctx.strokeStyle=stroke;ctx.lineWidth=width;ctx.stroke();}
    }
    const depth = ([x,y]) => y*Math.cos(azimuth)-x*Math.sin(azimuth);
    function sides(loop,z0,z1,fill,stroke) {
      const faces = loop.map((a,i) => {
        const b=loop[(i+1)%loop.length];
        return {distance:depth(a)+depth(b), points:[...atZ([a,b],z0),...atZ([b,a],z1)]};
      });
      faces.sort((a,b) => b.distance-a.distance);
      for (const face of faces) path(face.points,fill,stroke);
    }
    sides(plate,0,.6,'#172b32','#345357');
    // Draw the top as a single filled face with the measured holes cut out.
    ctx.beginPath();
    for (const loop of [plate,...openings]) trace(ctx,atZ(loop,.6).map(project));
    ctx.fillStyle='#223c43';
    ctx.fill('evenodd');
    ctx.save();
    ctx.clip('evenodd');
    for (let i=-8;i<=8;i++) {
      path([[i*.2,-1.5,.6],[i*.2,1.5,.6]],null,'#355259',.8,false);
    }
    for (let i=-7;i<=7;i++) {
      path([[-1.8,i*.2,.6],[1.8,i*.2,.6]],null,'#355259',.8,false);
    }
    ctx.restore();
    path(atZ(plate,.6),null,'#7caaa9',1.4);
    for (const rim of openings) path(atZ(rim,.6),'#0d1c22','#a9d0ca',1.8);

    ctx.save();
    ctx.globalAlpha = .77*ghost;
    for (const pin of [...pins].sort((a,b)=>depth(b[0])-depth(a[0]))) {
      sides(pin,1.1,1.5,'#416369','#688d8e');
      path(atZ(pin,1.5),'#88aaa7','#b5d5d0');
    }
    const plane = [[-.13,-.42],[1.26,-.42],[1.26,.89],[-.13,.89]];
    path(atZ(plane,zCut),'rgba(153,206,207,.15)','#9fcac9',1.3);
    ctx.restore();

    const angle = fit*40*Math.PI/180;
    const transform = ([x,y]) => [
        pivot[0]+(x-pivot[0])*Math.cos(angle)-(y-pivot[1])*Math.sin(angle)+fit*shift[0],
        pivot[1]+(x-pivot[0])*Math.sin(angle)+(y-pivot[1])*Math.cos(angle)+fit*shift[1]
    ];
    const data=window.pinSectionCells;
    const gridIndex=p<.47?0:p<.57?1:2;
    const grid=data.stages[gridIndex];
    ctx.save();
    ctx.globalAlpha=ease(p,.12,.22)*(1-ease(p,.60,.70))*.8;
    for (const {x,y,morton} of grid.cells) {
      const e=grid.pitch;
      path(atZ([[x,y],[x+e,y],[x+e,y+e],[x,y+e]],zTrace),
        morton===data.selectedMorton[gridIndex]?'#efb479':'#647f82','#a8d6cf',.75);
    }
    ctx.restore();
    pins.forEach((pin,index) => {
      const moved = pin.map(transform);
      ctx.save();
      ctx.globalAlpha = ease(p,.02,.14);
      if (descent>0 && ghost>0) {
        ctx.save();
        ctx.globalAlpha *= ghost*.73;
        ctx.setLineDash([2.5,4]);
        for (const point of pin) path([[...point,1.2],[...point,zTrace]],null,'#ffcd96',1,false);
        ctx.restore();
      }
      path(atZ(moved,zTrace),'rgba(244,180,116,.22)','#ffce96',2.5);
      if (index===0) {
        const [cx,cy]=project([...moved[1],zTrace]);
        ctx.beginPath();ctx.moveTo(cx,cy);ctx.lineTo(cx-29,cy-24);ctx.lineTo(cx-72,cy-24);
        ctx.strokeStyle='#ffce96';ctx.lineWidth=1;ctx.stroke();
        words('插脚 1',cx-82,cy-31,16,'#ffce96');
      }
      ctx.restore();
    });
    const zoom=505, local=([x,y])=>[757+(x-.19)*zoom,251-(y-.13)*zoom];
    function viewLoop(loop,fill,stroke,width) {
      ctx.beginPath();trace(ctx,loop.map(local));
      if(fill){ctx.fillStyle=fill;ctx.fill();}
      ctx.strokeStyle=stroke;ctx.lineWidth=width;ctx.stroke();
    }
    words('插脚 1 · 同一 XY 范围',568,45,24);
    words(p<.78?'俯视  /  原位轮廓局部':'俯视  /  跟随插脚中心',568,74,16,'#a2b9b7');
    const footprintAlpha=(1-ease(p,.64,.77))*.65;
    ctx.save();
    ctx.globalAlpha=footprintAlpha;
    for (const cell of grid.cells) {
      const [x,y]=local([cell.x,cell.y+grid.pitch]);
      const size=grid.pitch*zoom;
      ctx.fillStyle=cell.morton===data.selectedMorton[gridIndex]?'#e8b27f':'#668f92';
      ctx.fillRect(x+1,y+1,size-2,size-2);
      ctx.strokeStyle='#bdd7d0';ctx.lineWidth=1;ctx.strokeRect(x+.5,y+.5,size-1,size-1);
    }
    ctx.restore();
    if (p>=.78) {
      // Follow the known XY registration continuously in the detail view; remove its translation
      // from both outlines so the enlarged pin stays in frame. World view at left remains fixed.
      const center = pins[0].reduce(([x,y],[u,v])=>[x+u/4,y+v/4],[0,0]);
      const shifted = transform(center);
      const follow = ([x,y])=>[x-shifted[0]+center[0],y-shifted[1]+center[1]];
      const box=[547,92,398,310];ctx.save();
      ctx.beginPath();ctx.rect(...box);ctx.clip();
      viewLoop(openings[0].map(follow),'rgba(133,212,205,.09)','#9bdbd4',2);
      viewLoop(pins[0].map(v=>follow(transform(v))),'rgba(255,197,137,.12)','#ffce96',1.8);
      ctx.restore();
    } else {
      ctx.save();ctx.globalAlpha=.20+.80*ease(p,.52,.70);
      viewLoop(pins[0],null,'#ffce96',2.7);ctx.restore();
    }
    const witness=[.15,.039352696];
    if (p>=.64 && p<.78) {
      const a=local(witness),b=local([.20,.0287248694]);
      ctx.beginPath();ctx.moveTo(...a);ctx.lineTo(...b);
      ctx.strokeStyle='#fff4c8';ctx.lineWidth=4;ctx.stroke();
      ctx.fillStyle='#fff4c8';ctx.beginPath();ctx.arc(...a,4,0,2*Math.PI);ctx.fill();
    }
    const captions = p<.2?['水平切片','Z = 1.200 m']:
      p<.42?['沿 −Z 投到台面','(x, y, z) → (x, y, 0.600 m)']:
      p<.65?['回查对应的截面边界格',Math.round(grid.pitch*1000)+' mm     '+grid.cells.length+' 格']:
      p<.78?['把格内交线拼回轮廓','面 #1253  ·  8 段组成 1 个闭环']:
      ['三个轮廓一起配准',fit>.99?'插脚 1 与槽壁   侧隙 ≈ 4.00 mm':'平台固定   ·   轮廓保持相对位置'];
    words(captions[0],568,425,21,'#ffce96');words(captions[1],568,459,17);
    words(p<.20?'切面与源面相交，得到三组闭环':p<.81?'投影保留 X、Y，改变的是高度':'短边与长边同时对上，再读取侧隙',40,491,18);
    ctx.restore();
  };
})();
