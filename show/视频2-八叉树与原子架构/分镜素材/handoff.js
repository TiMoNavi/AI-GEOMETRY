(() => {
  const still = new Image();
  still.onload = () => window.dispatchEvent(new Event('boardassetready'));
  still.src = new URL('分镜素材/上一段终帧.webp', document.baseURI).href;

  function ramp(t, start, end) {
    const u = Math.max(0, Math.min(1, (t - start) / (end - start)));
    return u * u * (3 - 2 * u);
  }
  const mix = (a, b, u) => a + (b - a) * u;
  const color = (rgb, alpha) => 'rgba(' + rgb.join(',') + ',' + alpha + ')';
  const cyan = [145, 212, 216], amber = [255, 201, 139];
  function tint(a, b, u) {
    return a.map((v, i) => Math.round(mix(v, b[i], u)));
  }
  // At 37.000 s this illuminated seat sample is at (749, 466) in the 1920x1080 frame.
  const sample = [749, 466];
  const highlighted = 5;
  const coords = Array.from({length:8}, (_, i) =>
    [(i & 1) - .5, ((i >> 2) & 1) - .5, ((i >> 1) & 1) - .5]);
  const depthOrder = [0, 1, 2, 4, 3, 5, 6, 7];
  const corners = [[-1,-1,-1],[1,-1,-1],[1,-1,1],[-1,-1,1],
    [-1,1,-1],[1,1,-1],[1,1,1],[-1,1,1]];
  const faces = [[3,2,6,7], [2,1,5,6], [7,6,5,4]];
  const coldFaces = [[34,76,88],[22,58,71],[102,162,165]];
  const hotFaces = [[145,86,47],[99,61,44],[230,172,111]];

  function project(point) {
    const [x,y,z] = point;
    return [.82*x-.70*z, .32*x+.39*z-.91*y];
  }
  function poly(ctx, vertices) {
    ctx.beginPath();
    ctx.moveTo(...vertices[0]);
    for (const vertex of vertices.slice(1)) ctx.lineTo(...vertex);
    ctx.closePath();
  }
  function glass(ctx, center, side, warmth, alpha) {
    if (alpha < .001) return;
    const points = corners.map(p => project(p.map((v,i) => center[i] + v * side / 2)));
    const edge = tint(cyan, amber, warmth);
    ctx.lineJoin = 'round';
    // Subdued rear edges underneath translucent faces show the volume at rest.
    ctx.strokeStyle = color(edge, .20 * alpha);
    ctx.lineWidth = .75;
    for (const to of [1,3,4]) {
      ctx.beginPath(); ctx.moveTo(...points[0]); ctx.lineTo(...points[to]); ctx.stroke();
    }
    faces.forEach((face,i) => {
      const fill = tint(coldFaces[i], hotFaces[i], warmth);
      const grad = ctx.createLinearGradient(...points[face[0]], ...points[face[2]]);
      grad.addColorStop(0, color(fill, .78 * alpha));
      grad.addColorStop(1, color(tint(fill, [220,244,242], .13), .64 * alpha));
      poly(ctx,face.map(k => points[k]));
      ctx.fillStyle = grad; ctx.fill();
      ctx.strokeStyle = color(edge, (i === 2 ? .93 : .67) * alpha);
      ctx.lineWidth = i === 2 ? 1.45 : 1.05;
      ctx.stroke();
    });
  }

  function treeDot(ctx, p, tone, alpha, r=4) {
    ctx.fillStyle = color(tone, alpha);
    ctx.beginPath(); ctx.arc(...p, r, 0, 2*Math.PI); ctx.fill();
    ctx.strokeStyle = color(tone, .22*alpha); ctx.lineWidth=1;
    ctx.beginPath(); ctx.arc(...p, r+3.5, 0, 2*Math.PI); ctx.stroke();
  }
  function branch(ctx, source, target, progress, tone, opacity) {
    if (!progress) return;
    const [x,y]=source, [endX,endY]=target, mid=(x+endX)/2;
    // Draw a partial Bezier so each node arrives when its connecting line does.
    ctx.beginPath(); ctx.moveTo(x,y);
    for (let j=1; j<=20; j++) {
      const u=progress*j/20, v=1-u;
      ctx.lineTo(v*v*v*x+3*v*v*u*mid+3*v*u*u*mid+u*u*u*endX,
        mix(y,endY,3*u*u-2*u*u*u));
    }
    ctx.strokeStyle=color(tone, opacity); ctx.lineWidth=1.3; ctx.stroke();
    treeDot(ctx, target, tone, opacity*ramp(progress,.82,1),3.4);
  }
  function planes(ctx,center,size,t,start,end) {
    for(let axis=0;axis<3;axis++) {
      const phase=ramp(t,start+axis*.018,end+axis*.018);
      const pulse=Math.sin(Math.PI*phase);
      if(pulse<.01)continue;
      const square=[[-1,-1],[1,-1],[1,1],[-1,1]].map(([a,b])=>{
        const v=[...center];
        v[axis]+=size*.5*(-1+phase);
        v[(axis+1)%3]+=a*size*.52;v[(axis+2)%3]+=b*size*.52;
        return project(v);
      });
      poly(ctx,square);
      ctx.fillStyle=color(cyan,.18*pulse);ctx.fill();
      ctx.lineWidth=1.7;ctx.strokeStyle=color([204,251,246],.96*pulse);ctx.stroke();
    }
  }
  function tree(ctx, t, alpha) {
    ctx.save(); ctx.globalAlpha*=alpha;
    const root=[527,242], nodes=coords.map((_,i)=>[680,102+39*i]);
    const select=ramp(t,.43,.55);
    for(let i=0;i<8;i++) {
      const a = ramp(t,.29+i*.003,.41+i*.003);
      const active = i === highlighted;
      branch(ctx,root,nodes[i],a,active?tint(cyan,amber,select):cyan,active?.95:1-.59*select);
    }
    const parent = nodes[highlighted];
    for(let i=0;i<8;i++) {
      const a = ramp(t,.57+i*.003,.72+i*.003);
      branch(ctx,parent,[843,141+i*28],a,amber,.86);
    }
    treeDot(ctx,root,tint(cyan,amber,select),1,4.7);
    if(select) treeDot(ctx,parent,amber,select,4.4);
    ctx.restore();
  }

  window.drawHandoff = (ctx,w,h,progress) => {
    const t=Math.min(1,Math.max(0,progress));
    ctx.save();
    const back=ctx.createRadialGradient(w*.45,h*.46,0,w*.5,h*.5,w*.67);
    back.addColorStop(0,'#17252c'); back.addColorStop(.47,'#0d151c'); back.addColorStop(1,'#070b11');
    ctx.fillStyle=back; ctx.fillRect(0,0,w,h);
    const frame=Math.min(w/960,h/500);
    const offsetX=(w-960*frame)/2, offsetY=(h-500*frame)/2;
    const fit=Math.min(w/1920,h/1080);
    const anchorX=(w-1920*fit)/2+sample[0]*fit;
    const anchorY=(h-1080*fit)/2+sample[1]*fit;
    const approach=ramp(t,.015,.155);
    const centerX=mix(anchorX,offsetX+278*frame,approach);
    const centerY=mix(anchorY,offsetY+234*frame,approach);
    const stillAlpha=1-ramp(t,.035,.155);
    if(still.complete && still.naturalWidth && stillAlpha) {
      const zoom=fit*(1+1.6*approach);
      ctx.globalAlpha=stillAlpha;
      ctx.drawImage(still,centerX-sample[0]*zoom,centerY-sample[1]*zoom,1920*zoom,1080*zoom);
    }
    ctx.globalAlpha=1;
    const emerge=ramp(t,.02,.15), first=ramp(t,.29,.415), follow=ramp(t,.43,.55);
    const second=ramp(t,.57,.72), rootSpan=mix(3.5,174,approach);
    const selected=coords[highlighted];
    const pitch=rootSpan*.5*(1+.24*first);
    const selCenter=selected.map(v=>v*pitch);
    ctx.save(); ctx.translate(centerX,centerY); ctx.scale(frame,frame);
    if(first<1) glass(ctx,[0,0,0],rootSpan,mix(1,.08,approach),emerge*(1-ramp(first,0,.28)));
    planes(ctx,[0,0,0],rootSpan,t,.17,.30);
    if(first>0) {
      const childSide=rootSpan*.5*(1-.07*first);
      for(const i of depthOrder) {
        const pos=coords[i].map(v=>v*pitch);
        const active=i===highlighted;
        const alpha=ramp(first,0,.23)*(active?1-ramp(second,0,.26):1-.76*follow);
        glass(ctx,pos,childSide,active?follow:0,alpha);
      }
      planes(ctx,selCenter,childSide,t,.475,.595);
      if(second>0) {
        const innerPitch=childSide*.5*(1+.25*second), innerSide=childSide*.5*(1-.07*second);
        for(const i of depthOrder) {
          const pos=coords[i].map((v,k)=>selCenter[k]+v*innerPitch);
          glass(ctx,pos,innerSide,.68,ramp(second,0,.23));
        }
      }
    }
    ctx.restore();
    ctx.translate(offsetX,offsetY); ctx.scale(frame,frame);
    tree(ctx,t,ramp(t,.15,.25));
    const caption=ramp(t,.15,.24);
    if(caption) {
      ctx.textAlign='center'; ctx.textBaseline='middle';
      ctx.font='15px Consolas, monospace'; ctx.fillStyle=color(amber,.91*caption);
      const dimension=t<.35?'39 mm':t<.65?'19.5 mm':'9.75 mm';
      ctx.fillText(dimension,278,423);
      const finalHold=ramp(t,.72,.86);
      if(finalHold) {
        ctx.fillStyle=color([195,218,216],finalHold);
        ctx.font='17px Consolas,monospace';ctx.fillText('Node { bounds, children[8] }',690,423);
      }
    }
    ctx.restore();
  };
})();
