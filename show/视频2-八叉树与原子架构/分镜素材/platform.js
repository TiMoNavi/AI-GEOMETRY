// Horizontal observations from B002-platform-recursive.angrid, main steps 2, 3, 4.
// The cutting plane intersects four octants of each mixed node. The preorder
// stream visits (0,0), (1,0), (0,1), (1,1) in the platform's local XY frame.
// Digits identify the enclosed four-connected components returned by raster().
(() => {
  const sliceStreams = [
    '.....bbbb.bbbb.bsbs.ssss..bbbb.bbbb.ssss.ssss..bsbs.ssss.bsbs.ssss..ssss.sssb.ssss.sbsb...bbbb.bbbb.ssss.ssss..bbbb.bbbb.ssss.ssss..ssbs.ssss.bbbs.sssb..ssss.ssss.ssbs.ssss...bsbs.ssss.bsbs.ssss..ssss.ssss.ssss.ssss..bsbs.ssss.bsbb.ssbb..ssss.ssss.ssbb.ssbb...ssbb.bbsb.bbbb.ssss..bsss.ssss.ssss.ssss..ssss.ssss.ssbb.ssbb..ssss.ssss.ssbb.ssbb....bbbb.bebe.ssss.bebee..ssss.bebe.ssss.bebeee...ssss.bebe.ssss.bebee..ssss.bebe.ssbb.bebeee....bbee.bbeeee..bbee.bbeeeeee...bbee.bbeeee..bbee.bbeeeeeeee....bbee.beeeeeeeeeee',
    '.....ee.ebeb.bbss.ee.bbss.bbss..ebebs.ebebs.ssss..ee.bbss.bbss.ee.bbss.bbss.ssss.ssss...ebebs.ebebs.ssss..ebebs.ebebs.ssss..ssss.sss.sssb.ssss.s.bbbbs.sbss...ee.bbss.bbss.ee.bbss.bbss.ssss.ssss..ee.bbss.bbss.ee.bbss.bbss.ssss.ssss..ss.ssbss.ssss..bb0b.bsbs.bbsss.sss.sbbb..ssss.ssss.ss.bsbbs.ssss....ebebs.ebebs.ssss..ebebs.ebebs.ssss..ssss.ssss.ssss.ssss...ebebs.ebebs.ssss..ebebs.ebeb.ssbb.ss.ssbb.ssbb..ssss.ssss.ss.ssbb.ssbb.ss.ssbb.ssbb...ss.sssb.ssbs..sssb.b1bbs.sbss..bbbb.bbbb.sbss.bsss.ssss...bsbssss.ssss.ssss.ssss..ssss.ssss.ss.ssbb.ssbb.ss.ssbb.ssbb..ssss.ssss.ss.ssbb.ssbb.ss.ssbb.ssbb....ee.bbss.bbss.ee.bebee.ssss..bebee.bebeee..ssss..bebee.bebee.ssss..bebee.bebeeee...ssss..bebee.bebee.ssss..bebee.bebeee..ssss..bebee.bebee.ss.ssbb.ssbb..bebee.bebeeee.....ebee.bbeeee..bbee.bbeeeeee...bbee.bbeeee..bbee.bbeeeeeeee....bbee.bbeeee..bbee.bbeeeeee...bbee.bbeeee..bbee.bbeeeeeeeeee.....bbee.bbeeee..beeeeeeeeeeeeee',
    '.....ee.e.bbbse.bsbs..bbss.bbssss.ee..bbss.bbssss..bbss.bbssss..e.bsbse.bsbss.e.bsbse.bsbss.ssss..ee..bbss.bbssss..bbss.bbssss.ee..bbss.bbssss..bbss.bbssss.ssss.ssss...e.bsbse.bsbss.e.bsbse.bsbss.ssss..e.bsbse.bsbss.e.bsbse.bsbss.ssss..ssss.sss.sss.ssbb.ssss.s..sbsb.b000.bbsb.00bbs.s.sbssss...ee..bbss.bbssss..bbss.bbssss.ee..bbss.bbssss..bbss.bbssss.ssss.ssss..ee..bbss.bbssss..bbss.bbssss.ee..bbss.bbssss..bbss.bbssss.ssss.ssss..ss.ss.ssbsss.ssss...bb00.bsbb0.0b0b..ssbss.bssss..bbsb.bbbssss.sss.s.ssbb.sbsb.b222..ssss.ssss.ss..ssbss.bb2b.ssbss.ssss....e.bsbse.bsbss.e.bsbse.bsbss.ssss..e.bsbse.bsbss.e.bsbse.bsbss.ssss..ssss.ssss.ssss.ssss...e.bsbse.bsbss.e.bsbse.bsbss.ssss..e.bsbse.bsbss.e.bsbse.bsbb.ss.ssbb.ssbb.ss.ss.ssbb.ssbb.ss.ssbb.ssbb..ssss.ssss.ss.ss.ssbb.ssbb.ss.ssbb.ssbb.ss.ss.ssbb.ssbb.ss.ssbb.ssbb...ss.sss.ssbb.ss.ssbss..sss.sbss..bbb22.bbsb.22bbs.s.sbssss...sbsb.b111.sbss.b1bb..bb1b.ssbb.111b.bbbs.s.sbssss..bbsssss.ssss....2bbbs.bsbsssss.ssss.ssss.ssss..ssss.ssss.ss.ss.ssbb.ssbb.ss.ssbb.ssbb.ss.ss.ssbb.ssbb.ss.ssbb.ssbb..ssss.ssss.ss.ss.ssbb.ssbb.ss.ssbb.ssbb.ss.ss.ssbb.ssbb.ss.ssbb.ssbb....ee..bbss.bbssss..bbss.bbssss.ee..bbsbe.sbsbee.ssss...sbsbe.sbsbee..sbsbe.sbsbeee..ssss...sbsbe.sbsbee..sbsbe.sbsbee.ssss...sbsbe.sbsbee..sbsbe.sbsbeeee...ssss...sbsbe.sbsbee..sbsbe.sbsbee.ssss...sbsbe.sbsbee..sbsbe.sbsbeee..ssss...sbsbe.sbsbee..sbsbe.sbsbee.ss.ss.ssbb.ssbb.ss.ssbb.ssbb...sbsbe.sbsbee..sbsbe.sbbbeeee.....e.bbeeee..bbee.bbeeeeee...bbee.bbeeee..bbee.bbeeeeeeee....bbee.bbeeee..bbee.bbeeeeee...bbee.bbeeee..bbee.bbeeeeeeeeee.....bbee.bbeeee..bbee.bbeeeeee...bbee.bbeeee..bbee.bbeeeeeeee....bbee.bbeeee..bbee.bbeeeeee...bbee.bbeeee..bbee.bbeeeeeeeeeeee......bbee.bbeeee..bbee.bbeeeeee...bbeeeeeeeeeeeeeeee',
  ];
  const rootX = -0.10000004768371595;
  const rootY = -0.20000000000000018;
  const rootSize = 6.4;
  const pitchMm = [200, 100, 50];
  const colors = {
    solid: '#395452',
    boundary: '#8eafa9',
    candidate: '#ffbb78',
    text: '#e3ece7',
    muted: '#9aada8',
    marks: '#708783',
  };
  const sans = '"Microsoft YaHei", "PingFang SC", sans-serif';
  const mono = '"Cascadia Mono", Consolas, monospace';

  function readSlice(stream) {
    let cursor = 0;
    const regions = new Set();
    function nodeAt(x, y, size) {
      const state = stream[cursor++];
      const node = {state, x, y, size};
      if (state === '.') {
        const half = size / 2;
        node.children = [
          nodeAt(x, y, half), nodeAt(x + half, y, half),
          nodeAt(x, y + half, half), nodeAt(x + half, y + half, half),
        ];
      } else if (/\d/.test(state)) {
        regions.add(state);
      }
      return node;
    }
    const root = nodeAt(rootX, rootY, rootSize);
    return {root, count: regions.size};
  }

  const slices = sliceStreams.map(readSlice);
  const overview = {left: 59, bottom: 429, scale: 106, x: -.23, y: -.25, w: 436, h: 378};
  const detail = {left: 580, bottom: 413, scale: 240, x: 1.16, y: .78, w: 348, h: 348};

  function line(ctx, color, width, x1, y1, x2, y2) {
    ctx.strokeStyle = color;
    ctx.lineWidth = width;
    ctx.beginPath();
    ctx.moveTo(x1, y1);
    ctx.lineTo(x2, y2);
    ctx.stroke();
  }

  function words(ctx, value, x, y, size, color, font = sans) {
    ctx.font = size + 'px ' + font;
    ctx.fillStyle = color;
    ctx.fillText(value, x, y);
  }

  function cell(ctx, node, view, inset, alpha) {
    if (node.state === 'e' || alpha <= 0) return;
    const side = node.size * view.scale;
    const x = view.left + (node.x - view.x) * view.scale;
    const y = view.bottom - (node.y - view.y) * view.scale - side;
    const edge = Math.min(1.15, side * .047);
    const gap = (1 - inset) * side / 2 + edge / 2;
    ctx.globalAlpha = alpha;
    ctx.fillStyle = node.state === 's' ? colors.solid : node.state === 'b' ? colors.boundary : colors.candidate;
    ctx.fillRect(x + gap, y + gap, side - gap * 2, side - gap * 2);
  }

  function paintBranch(ctx, oldNode, newNode, view, t, alpha) {
    const {x, y, size} = newNode;
    if (x + size < view.x || y + size < view.y ||
        (x - view.x) * view.scale >= view.w || (y - view.y) * view.scale >= view.h) return;
    if (oldNode.children && newNode.children) {
      for (let i = 0; i < 4; i++) {
        paintBranch(ctx, oldNode.children[i], newNode.children[i], view, t, alpha);
      }
    } else if (newNode.children) {
      // Only the formerly terminal boundary cells gain new children. Keep the
      // parent footprint visible while the four intersected octants open.
      cell(ctx, oldNode, view, 1, (1 - t) * alpha);
      for (const child of newNode.children) {
        cell(ctx, child, view, .80 + t * .20, t * alpha);
      }
    } else if (oldNode.state === newNode.state || t === 1) {
      cell(ctx, newNode, view, 1, alpha);
    } else {
      cell(ctx, oldNode, view, 1, (1 - t) * alpha);
      cell(ctx, newNode, view, 1, t * alpha);
    }
  }

  function drawViewport(ctx, view, a, b, t) {
    ctx.save();
    ctx.beginPath();
    ctx.rect(view.left, view.bottom - view.h, view.w, view.h);
    ctx.clip();
    ctx.fillStyle = '#14211ff0';
    ctx.fillRect(view.left, view.bottom - view.h, view.w, view.h);
    paintBranch(ctx, slices[a].root, slices[b].root, view, t, ctx.globalAlpha);
    ctx.restore();
  }

  // Rounded for drawing. platform-leaf.json retains the full-precision source-mesh receipt.
  const leaf = {
    localLower: [1.4499999523, 1.2, .3],
    worldLower: [-.35, -.30, .30],
    width: .05,
    source: [[-.45704794,-.36306912,.60000002],[-.45704794,-.36306912,.17],[-.18510006,-.21847188,.17]],
    patch: [[-.33843217,-.3,.3],[-.3,-.27956526,.3],[-.3,-.27956526,.35],[-.33843217,-.3,.35]],
    normal: [.469471517,-.882947617,0],
  };

  function ramp(t, a, b) {
    const u = Math.max(0, Math.min(1, (t-a)/(b-a)));
    return u*u*(3-2*u);
  }

  function selectedCell(ctx, view, amount) {
    const x = view.left + (leaf.localLower[0] - view.x) * view.scale;
    const y = view.bottom - (leaf.localLower[1] - view.y + leaf.width) * view.scale;
    const size = leaf.width * view.scale;
    ctx.save();
    ctx.globalAlpha *= amount;
    ctx.strokeStyle = '#fff0cb';
    ctx.lineWidth = 2;
    ctx.strokeRect(x,y,size,size);
    ctx.restore();
    return [x + size/2, y + size/2];
  }

  function sectionSheet(ctx, p, picked) {
    const stage = p < .57 ? 0 : 1;
    const start = stage === 0 ? .22 : .57;
    const u = Math.max(0, Math.min(1, (p - start) / .17));
    const mix = u * u * (3 - 2 * u);
    const current = stage + (mix >= .5 ? 1 : 0);
    ctx.textAlign = 'left';
    ctx.textBaseline = 'alphabetic';

    words(ctx, 'B002', 57, 32, 17, colors.text, mono);
    words(ctx, '平台俯视 · 局部坐标', 113, 32, 17, colors.text);
    words(ctx, 'Z = 0.300 m', 345, 32, 15, colors.muted, mono);
    words(ctx, '接口局部', 580, 32, 17, colors.text);
    ctx.textAlign = 'right';
    words(ctx, pitchMm[current] + ' mm', 927, 32, 23, colors.text, mono);
    ctx.textAlign = 'left';

    drawViewport(ctx, overview, stage, stage + 1, mix);
    drawViewport(ctx, detail, stage, stage + 1, mix);
    const boxX = overview.left + (detail.x - overview.x) * overview.scale;
    const boxY = overview.bottom - (detail.y - overview.y) * overview.scale;
    const boxW = detail.w / detail.scale * overview.scale;
    const boxH = detail.h / detail.scale * overview.scale;
    ctx.strokeStyle = '#cedbd6b0';
    ctx.lineWidth = 1;
    ctx.setLineDash([5, 5]);
    ctx.strokeRect(boxX, boxY - boxH, boxW, boxH);
    ctx.setLineDash([]);
    line(ctx, '#b9cbc780', .8, boxX + boxW, boxY - boxH, detail.left, detail.bottom - detail.h);
    line(ctx, '#b9cbc780', .8, boxX + boxW, boxY, detail.left, detail.bottom);
    ctx.strokeStyle = '#95aaa6';
    ctx.strokeRect(detail.left, detail.bottom - detail.h, detail.w, detail.h);

    for (let i = 0; i <= 3; i++) {
      const x = overview.left + (i - overview.x) * overview.scale;
      const y = overview.bottom - (i - overview.y) * overview.scale;
      line(ctx, colors.marks, 1, x, overview.bottom + 3, x, overview.bottom + 9);
      line(ctx, colors.marks, 1, overview.left - 9, y, overview.left - 3, y);
      ctx.textAlign = 'center';
      words(ctx, i, x, overview.bottom + 25, 13, colors.muted, mono);
      ctx.textAlign = 'right';
      words(ctx, i, overview.left - 13, y + 4, 13, colors.muted, mono);
    }
    ctx.textAlign = 'right';
    words(ctx, 'X / m', overview.left + overview.w, overview.bottom + 25, 13, colors.muted, mono);
    ctx.textAlign = 'left';
    words(ctx, 'Y / m', 12, overview.bottom - overview.h + 1, 13, colors.muted, mono);
    words(ctx, '封闭空区候选', 580, 454, 17, colors.muted);
    words(ctx, slices[current].count + ' 处', 705, 454, 24, colors.candidate);
    for (const [x, color, label] of [
      [59, colors.solid, '实格'], [151, colors.boundary, '边界格'], [262, colors.candidate, '封闭空区候选'],
    ]) {
      ctx.fillStyle = color;
      ctx.fillRect(x, 477, 11, 11);
      words(ctx, label, x + 20, 488, 15, colors.muted);
    }
    if (picked>0) {
      selectedCell(ctx,overview,picked);
      const [x,y] = selectedCell(ctx,detail,picked);
      ctx.save();
      ctx.globalAlpha *= picked;
      line(ctx,'#fff0cb',1.2,x-4,y-6,x-35,y-54);
      const text='槽 1 · 槽壁边界格';
      ctx.font='16px '+sans;
      const width=ctx.measureText(text).width;
      ctx.fillStyle='#102026';
      ctx.fillRect(x-41,y-77,width+12,25);
      words(ctx,text,x-35,y-59,16,'#fff0cb');
      ctx.restore();
    }
  }

  function face(ctx, points, fill, stroke, width=1) {
    ctx.beginPath();
    ctx.moveTo(...points[0]);
    for (const v of points.slice(1)) ctx.lineTo(...v);
    ctx.closePath();
    if (fill) {ctx.fillStyle=fill;ctx.fill();}
    ctx.strokeStyle=stroke;
    ctx.lineWidth=width;
    ctx.stroke();
  }

  function projector(origin, cx, cy, scale) {
    // Orthonormal camera axes. World +Z points up in both views.
    const a=-.30, el=.40;
    return ([x,y,z]) => {
      x-=origin[0];y-=origin[1];z-=origin[2];
      return [cx+scale*(Math.cos(a)*x-Math.sin(a)*y),
              cy-scale*(Math.sin(el)*(Math.sin(a)*x+Math.cos(a)*y)+Math.cos(el)*z)];
    };
  }

  function wireCube(ctx, project, front) {
    const points=Array.from({length:8},(_,i)=>project(leaf.worldLower.map((lo,d)=>lo+((i>>d)&1)*leaf.width)));
    // Back = -X,+Y,-Z for this camera. Front-most edges are retained over the patch.
    for (let i=0;i<8;i++) for (const bit of [1,2,4]) {
      if (i&bit) continue;
      const j=i|bit;
      const isFront=(i===5 || j===5);
      if (isFront===front) line(ctx,front?'#bdd5cf':'#688985',front?1.6:1,...points[i],...points[j]);
    }
  }

  function surfaceSheet(ctx,p) {
    const patchReveal=ramp(p,.72,.84), pointReveal=ramp(p,.85,.95);
    const origin=leaf.worldLower.map(v=>v+leaf.width/2);
    const full=projector([-.329,-.283,.38],173,233,590);
    const zoom=projector(origin,617,202,3100);
    words(ctx,'B002  /  1 号槽壁',42,33,19,colors.text);
    words(ctx,'原 GLB 三角面 #32',42,75,20,colors.text);
    words(ctx,'GLB 源面与叶格交集',402,75,20,colors.text);
    words(ctx,'50 mm',811,75,18,colors.muted,mono);
    face(ctx,leaf.source.map(full),'rgba(120,168,160,.21)','#89b4b0',1.6);
    wireCube(ctx,full,false);
    face(ctx,leaf.patch.map(full),'#e7b079','#ffe3ac',1.6);
    wireCube(ctx,full,true);
    const anchor=full(origin);
    line(ctx,'#698c89',1,anchor[0]+19,anchor[1],293,anchor[1]);
    line(ctx,'#698c89',1,293,anchor[1],348,195);
    line(ctx,'#698c89',1,348,195,402,195);
    words(ctx,'L7   Morton 16073',42,425,16,colors.muted,mono);
    words(ctx,'geometry-read-cell-surface',42,460,15,colors.text,mono);
    wireCube(ctx,zoom,false);
    ctx.save();ctx.globalAlpha*=patchReveal;
    face(ctx,leaf.patch.map(zoom),'rgba(246,178,108,.51)','#ffcf98',2);
    const centroid=leaf.patch[0].map((_,i)=>leaf.patch.reduce((sum,v)=>sum+v[i],0)/4);
    const [x,y]=zoom(centroid), [tx,ty]=zoom(centroid.map((v,i)=>v+.035*leaf.normal[i]));
    const theta=Math.atan2(ty-y,tx-x);
    line(ctx,'#ffcf98',1.8,x,y,tx,ty);
    for (const offset of [-.55,.55]) line(ctx,'#ffcf98',1.8,tx,ty,tx-8*Math.cos(theta+offset),ty-8*Math.sin(theta+offset));
    words(ctx,'n',tx+7,ty+6,17,colors.candidate,mono);
    ctx.restore();
    wireCube(ctx,zoom,true);
    ctx.save();ctx.globalAlpha*=pointReveal;
    const [px,py]=zoom(leaf.patch[0]);
    ctx.fillStyle='#fff3d3';ctx.beginPath();ctx.arc(px,py,4,0,Math.PI*2);ctx.fill();
    words(ctx,'P',px-19,py+14,17,'#fff3d3',mono);
    words(ctx,'裁片 4 顶点　·　AnGrid 世界坐标（m）',402,372,19,colors.text);
    words(ctx,'P  (−0.338432, −0.300000, 0.300000)',402,416,18,colors.candidate,mono);
    words(ctx,'n  (+0.469472, −0.882948, 0.000000)',402,452,18,colors.text,mono);
    ctx.restore();
  }

  window.drawPlatform = function drawPlatform(ctx, w, h, progress) {
    const p=Math.max(0,Math.min(1,progress));
    const scale=Math.min(w/960,h/500);
    ctx.save();
    ctx.translate((w-960*scale)/2,(h-500*scale)/2);
    ctx.scale(scale,scale);
    ctx.textAlign='left';ctx.textBaseline='alphabetic';
    const switchView=ramp(p,.58,.65);
    if(switchView<1) {
      ctx.save();ctx.globalAlpha*=1-switchView;
      sectionSheet(ctx,Math.min(1,p/.51),ramp(p,.47,.54));
      ctx.restore();
    }
    if(switchView>0) {
      ctx.save();ctx.globalAlpha*=switchView;
      surfaceSheet(ctx,p);
      ctx.restore();
    }
    ctx.restore();
  };
})();
