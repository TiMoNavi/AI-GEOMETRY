// Atlas views are rasterized from the named nodes of the official AI_Geometry_Input.glb.
(() => {
  'use strict';
  const atlas = new Image();
  atlas.onload = () => window.dispatchEvent(new Event('boardassetready'));
  atlas.src = new URL('queue-atlas.webp', document.currentScript.src).href;
  const items = [
    ['A001', '球体'], ['A002', '方体'], ['C040', '椅子'], ['B001', '火箭'], ['B002', '发射台']
  ];
  function smooth(a,b,p) {
    const t=Math.max(0,Math.min(1,(p-a)/(b-a)));
    return t*t*(3-2*t);
  }
  function corners(ctx,left,top,right,bottom) {
    ctx.beginPath();
    for (const [x,dx] of [[left,1],[right,-1]]) {
      for (const [y,dy] of [[top,1],[bottom,-1]]) {
        ctx.moveTo(x+13*dx,y); ctx.lineTo(x,y);ctx.lineTo(x,y+13*dy);
      }
    }
    ctx.stroke();
  }
  window.drawQueue = function drawQueue(ctx,w,h,p) {
    const fit=Math.min(w/960,h/500);
    ctx.save();
    ctx.translate((w-960*fit)/2,(h-500*fit)/2);ctx.scale(fit,fit);
    ctx.beginPath();ctx.rect(0,0,960,500);ctx.clip();
    const travel=smooth(.07,.78,p), selected=smooth(.58,.86,p);
    const scale=.97+.23*travel, baseline=353+9*travel;
    const start=109-237*travel, spacing=181+25*travel;
    const rule=ctx.createLinearGradient(0,0,960,0);
    rule.addColorStop(0,'#91b7b500');rule.addColorStop(.1,'#91b7b54d');
    rule.addColorStop(.89,'#91b7b54d');rule.addColorStop(1,'#91b7b500');
    ctx.lineWidth=1;ctx.strokeStyle=rule;ctx.beginPath();ctx.moveTo(10,baseline+1);ctx.lineTo(950,baseline+1);ctx.stroke();
    for (let i=0;i<items.length;i++) {
      const x=start+i*spacing;
      const opacity=i<3 ? 1-.76*selected : 1;
      ctx.save();ctx.globalAlpha=opacity;
      if (atlas.complete && atlas.naturalWidth) {
        ctx.drawImage(atlas,i*464,0,464,520,x-116*scale,baseline-4-260*scale,232*scale,260*scale);
      }
      ctx.strokeStyle='#83a5a4';ctx.beginPath();ctx.moveTo(x,baseline+1);ctx.lineTo(x,baseline+8);ctx.stroke();
      ctx.textAlign='center';ctx.fillStyle=i===3 && selected>.3 ? '#f1c292' : '#b8d1cc';
      ctx.font='18px ui-monospace, Consolas, monospace';ctx.fillText(items[i][0],x,baseline+39);
      ctx.fillStyle='#acc3c0';ctx.font='16px "Field Sans","Microsoft YaHei",sans-serif';ctx.fillText(items[i][1],x,baseline+65);
      ctx.restore();
    }
    if (selected>0) {
      ctx.save(); ctx.globalAlpha=selected; ctx.strokeStyle='#e8b382'; ctx.lineWidth=1.6;
      const cx=start+3*spacing;
      corners(ctx,cx-66*scale,baseline-235*scale,cx+66*scale,baseline-7*scale);
      ctx.restore();
    }
    ctx.restore();
  };
})();
