// World-space evidence from the official B001 mesh and six local-refinement receipts in
// outputs/task10-recursive-refinement/locally-refined-docked.json. Replayed B001 asset
// sha256:82c670af2a40d1b663dd2a8f47ede5ae76bc50e4a004c7dd5394ef338f204c5f.
// D5 addresses were read on the base snapshot. D6/7 were read after the 50 mm refinement.
(() => {
  const root = [-.3,-.7,1.1];
  const selectedMorton = [26,214,1713];
  const sectionZ = 1.2000000178813934;
  const widths = [.2,.1,.05];
const pinTriangles = [[[0.0695855618,0.2609134316,1.1000000238],[0.0280032158,0.0652839094,1.1000000238],[0.0280032158,0.0652839094,1.5]],[[0.0695855618,0.2609134316,1.1000000238],[0.0280032158,0.0652839094,1.5],[0.0695855618,0.2609134316,1.5]],[[0.3630298674,0.1985399127,1.1000000238],[0.0695855618,0.2609134316,1.1000000238],[0.0695855618,0.2609134316,1.5]],[[0.3630298674,0.1985399127,1.1000000238],[0.0695855618,0.2609134316,1.5],[0.3630298674,0.1985399127,1.5]],[[0.3214475214,0.0029104054,1.5],[0.3214475214,0.0029104054,1.1000000238],[0.3630298674,0.1985399127,1.1000000238]],[[0.3214475214,0.0029104054,1.5],[0.3630298674,0.1985399127,1.1000000238],[0.3630298674,0.1985399127,1.5]],[[0.0280032158,0.0652839094,1.5],[0.0280032158,0.0652839094,1.1000000238],[0.3214475214,0.0029104054,1.1000000238]],[[0.0280032158,0.0652839094,1.5],[0.3214475214,0.0029104054,1.1000000238],[0.3214475214,0.0029104054,1.5]],[[0.0695855618,0.2609134316,1.1000000238],[0.3630298674,0.1985399127,1.1000000238],[0.3214475214,0.0029104054,1.1000000238]],[[0.0695855618,0.2609134316,1.1000000238],[0.3214475214,0.0029104054,1.1000000238],[0.0280032158,0.0652839094,1.1000000238]]];
  const addresses = [[19,23,26,27,30,31,129,133,136,137,140,141],[155,159,187,191,210,211,214,215,218,222,242,243,246,247,250,254,1033,1035,1037,1039,1065,1067,1069,1071,1088,1089,1090,1091,1094,1095,1096,1098,1100,1102,1122,1123,1126,1127,1128,1130,1132,1134],[1241,1242,1243,1245,1246,1247,1273,1274,1275,1277,1278,1279,1497,1498,1499,1501,1502,1503,1529,1530,1531,1533,1534,1535,1680,1681,1682,1683,1684,1685,1688,1689,1690,1691,1692,1693,1712,1713,1716,1717,1720,1721,1724,1725,1744,1746,1748,1750,1776,1778,1780,1782,1936,1937,1940,1941,1944,1945,1948,1949,1968,1969,1972,1973,1976,1977,1980,1981,2000,2002,2004,2006,2032,2034,2036,2038,8264,8265,8266,8267,8268,8270,8271,8281,8283,8285,8287,8296,8298,8299,8300,8302,8303,8313,8315,8317,8319,8520,8522,8523,8524,8526,8527,8537,8539,8541,8543,8552,8554,8555,8556,8558,8559,8569,8571,8573,8575,8704,8705,8706,8707,8712,8713,8714,8715,8720,8721,8722,8724,8725,8726,8728,8729,8732,8733,8752,8753,8754,8756,8757,8758,8760,8761,8764,8765,8768,8769,8770,8771,8772,8773,8775,8784,8785,8788,8789,8800,8801,8803,8804,8805,8807,8816,8817,8820,8821,8976,8977,8978,8980,8981,8982,8984,8985,8988,8989,9008,9009,9010,9012,9013,9014,9016,9017,9020,9021,9024,9025,9027,9028,9029,9031,9040,9041,9044,9045,9056,9057,9059,9060,9061,9063,9072,9073,9076,9077]];
  const contourCells = [[19,26,27,129,136,137],[159,214,215,222,1037,1039,1094,1095,1100,1102],[1273,1274,1275,1712,1713,1720,1721,1776,1778,8296,8298,8299,8313,8315,8752,8753,8754,8760,8761,8800,8801,8803,8816,8817]];
  const patchWorld = [[0.15,0.039352696,1.2],[0.2,0.0287248694,1.2],[0.2,0.0287248694,1.25],[0.15,0.039352696,1.25]];
  const normalWorld = [-0.2079116634,-0.9781476066,0.0];
  const segmentWorld = [[0.2,0.0287248694,1.2000000179],[0.15,0.039352696,1.2000000179]];
  const sections = [[1254,[[0.3214475214,0.0029104054,1.2000000179],[0.248086445,0.0185037814,1.2000000179]]],[1251,[[0.3214475214,0.0029104054,1.2000000179],[0.3526342809,0.1496325359,1.2000000179]]],[1253,[[0.248086445,0.0185037814,1.2000000179],[0.0280032158,0.0652839094,1.2000000179]]],[1247,[[0.0280032158,0.0652839094,1.2000000179],[0.0591899753,0.2120060511,1.2000000179]]],[1252,[[0.3526342809,0.1496325359,1.2000000179],[0.3630298674,0.1985399127,1.2000000179]]],[1250,[[0.3630298674,0.1985399127,1.2000000179],[0.289668791,0.2141332924,1.2000000179]]],[1248,[[0.0591899753,0.2120060511,1.2000000179],[0.0695855618,0.2609134316,1.2000000179]]],[1249,[[0.289668791,0.2141332924,1.2000000179],[0.0695855618,0.2609134316,1.2000000179]]]];
  function cellOrigin(depth, morton, pitch) {
    const indices=[0,0,0];
    for(let bit=0;bit<depth;bit++) {
      for(let axis=0;axis<3;axis++) indices[axis]+=((morton>>(3*bit+axis))&1)*2**bit;
    }
    return root.map((base,i)=>base+indices[i]*pitch);
  }
  const grids=addresses.map((keys,i)=>keys.map(key=>({
    key, lower:cellOrigin(5+i,key,widths[i]), size:widths[i]
  })));
  const selected=grids.map((cells,i)=>cells.find(cell=>cell.key===selectedMorton[i]));
  window.pinSectionCells={
    pin:1,z:sectionZ,face:1253,selectedMorton,
    stages:contourCells.map((keys,i)=>({
      depth:i+5,pitch:widths[i],cells:keys.map(morton=>{
        const [x,y,z]=cellOrigin(i+5,morton,widths[i]);
        return {morton,x,y,z};
      })
    }))
  };

  const faces=[[0,1,5,4],[1,3,7,5],[4,5,7,6]];
  const viewCenter=[.18,.12,1.30];
  function project(center,screenX,screenY,scale) {
    return point=>{
      const [x,y,z]=point.map((v,i)=>v-center[i]);
      return [screenX+scale*(x*.862+y*.507),
              screenY+scale*(x*.152-y*.258-z*.954)];
    };
  }
  function depth(point) {return .484*point[0]-.822*point[1]+.3*point[2];}
  function trace(ctx,points,fill,stroke,weight=1,close=true) {
    ctx.beginPath();
    ctx.moveTo(...points[0]);for(const point of points.slice(1))ctx.lineTo(...point);
    if(close)ctx.closePath();
    if(fill){ctx.fillStyle=fill;ctx.fill();}
    if(stroke){ctx.strokeStyle=stroke;ctx.lineWidth=weight;ctx.stroke();}
  }
  function cube(ctx,cell,pr,stroke,fill,weight) {
    const corners=Array.from({length:8},(_,id)=>pr(cell.lower.map((val,i)=>val+((id>>i)&1)*cell.size)));
    for(const face of faces)trace(ctx,face.map(index=>corners[index]),fill,stroke,weight);
  }
  function words(ctx,txt,x,y,font=18,tone='#c2d9d6',mono=false) {
    ctx.font=font+'px '+(mono?'Consolas,monospace':'"Microsoft YaHei",sans-serif');
    ctx.fillStyle=tone;ctx.fillText(txt,x,y);
  }
  function ease(p,start,end) {
    const t=Math.max(0,Math.min(1,(p-start)/(end-start)));
    return t*t*(3-2*t);
  }
  grids.forEach(cells=>cells.sort((a,b)=>depth(a.lower)-depth(b.lower)));
  const sourceFaces=pinTriangles.map((points,i)=>({
    points,id:i+1247,order:points.reduce((sum,p)=>sum+depth(p)/3,0)
  })).sort((a,b)=>a.order-b.order);
  const context=project(viewCenter,254,263,570);
  const gold='#ffca8e',cyan='#9bcfd0',dim='#90a8a9';
  function leftView(ctx,t,stage,weights) {
    const revealed=ease(t,.54,.69),section=ease(t,.77,.87);
    for(const f of sourceFaces) {
      trace(ctx,f.points.map(context),f.id===1253 && revealed>.05?'#674d3d':'#233a41','#608286',.8);
    }
    for(let i=0;i<3;i++) {
      if(weights[i]<.001)continue;
      ctx.save();ctx.globalAlpha=weights[i]*(1-.65*revealed);
      for(const cell of grids[i])cube(ctx,cell,context,'rgba(149,213,211,.35)','rgba(87,150,155,.025)',.85);
      ctx.restore();
    }
    cube(ctx,selected[stage],context,gold,'rgba(255,190,125,.17)',1.8);
    if(revealed>0)trace(ctx,patchWorld.map(context),'rgba(255,188,110,'+(.75*revealed)+')',gold,1.5);
    if(section>0) {
      ctx.save();ctx.globalAlpha=section;
      for(const [,points] of sections)trace(ctx,points.map(context),null,'#ffdaa7',2.5,false);
      ctx.restore();
    }
  }
  function rightView(ctx,t,stage) {
    const cell=selected[stage],center=cell.lower.map(x=>x+cell.size/2);
    const detail=project(center,704,235,160/cell.size);
    const patch=ease(t,.54,.7),cross=ease(t,.78,.88);
    cube(ctx,cell,detail,cyan,'rgba(105,169,175,.08)',1.1);
    if(stage<2)cube(ctx,selected[stage+1],detail,gold,'rgba(232,165,99,.19)',1.8);
    if(patch>0){
      ctx.save();ctx.globalAlpha=patch;
      trace(ctx,patchWorld.map(detail),'rgba(243,165,92,.5)',gold,2);
      for(const vertex of patchWorld) {
        ctx.beginPath();ctx.arc(...detail(vertex),3,0,2*Math.PI);ctx.fillStyle='#ffdda6';ctx.fill();
      }
      ctx.restore();
    }
    if(cross>0) {
      ctx.save();ctx.globalAlpha=cross;
      trace(ctx,segmentWorld.map(detail),null,'#fff4d5',4,false);
      ctx.restore();
    }
    words(ctx,'D'+(5+stage)+' / Morton '+selectedMorton[stage],541,385,17,dim,true);
    if(t<.54) {
      words(ctx,stage<2?'暖色框出下一层子格':'已到本次目标格宽',541,418,20,gold);
    } else {
      words(ctx,'源面 #1253 · 格内四边形',541,418,20,gold);
      words(ctx,'n = ('+normalWorld.map(v=>v.toFixed(3)).join(', ')+')',541,447,16,dim,true);
    }
    if(cross>0)words(ctx,'白线 · 面片与水平切面的交线',541,479,17,'#eee4cd');
  }

  window.drawPinRefinement=(ctx,w,h,p)=>{
    ctx.save();
    const fit=Math.min(w/960,h/540);
    ctx.translate((w-960*fit)/2,(h-540*fit)/2);ctx.scale(fit,fit);
    ctx.textBaseline='alphabetic';ctx.textAlign='left';ctx.lineJoin='round';
    const first=ease(p,.18,.28),second=ease(p,.38,.48);
    const weights=[1-first,first-second,second],stage=second>=.5?2:first>=.5?1:0;
    words(ctx,'B001 · 插脚 1',62,58,24,'#e0ebe8');
    words(ctx,'选中边界格放大',541,58,23,'#e0ebe8');
    leftView(ctx,p,stage,weights);
    rightView(ctx,p,stage);
    words(ctx,'表面相交格',61,436,17,dim);
    words(ctx,(widths[stage]*1000)+' mm',61,474,31,gold,true);
    if(p>=.83) {
      words(ctx,'水平截面  Z = 1.200 m',217,436,17,dim);
      words(ctx,'8 条源面交线组成闭环',217,474,17,'#e4e3d4');
    }
    ctx.restore();
  };
})();
