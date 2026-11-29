(() => {
  const base = new URL('../../../outputs/task10-recursive-refinement/screenshots/', document.currentScript.src);
  const stages = [
    {prefix:'initial', title:'原始位置', step:2, note:'B001 在上方，B002 固定在下方'},
    {prefix:'local-refinement', title:'局部细化后的同一位置', step:8, note:'观察箭底和台面，接口格已经变细'}
  ];
  for (const stage of stages) {
    stage.views = ['isometric','front'].map(view => {
      const img = new Image();
      img.onload = () => window.dispatchEvent(new Event('boardassetready'));
      img.src = new URL('coarse_to_fine_local_refinement-'+stage.prefix+'-'+view+'.png',base).href;
      return img;
    });
  }
  window.drawProjectViews = (ctx,w,h,p) => {
    const stage=stages[p<.55?0:1];
    const scale=Math.min(w/960,h/540);
    ctx.save();ctx.translate((w-960*scale)/2,(h-540*scale)/2);ctx.scale(scale,scale);
    const text=(value,x,y,size,tone)=>{
      ctx.font=size+'px "Field Sans","Microsoft YaHei",sans-serif';
      ctx.fillStyle=tone;ctx.fillText(value,x,y);
    };
    text('第十题工程  /  '+stage.title,37,45,24,'#e0eae7');
    text('Step '+stage.step+'   ·   capture_view',637,43,19,'#a6c2bf');
    const views=[[37,67,413],[512,103,342]];
    stage.views.forEach((image,i)=>{
      const [x,y,side]=views[i];
      if (image.complete&&image.naturalWidth) ctx.drawImage(image,x,y,side,side);
      text(['等轴视图','正视图'][i],x,y+side+27,18,'#c3d8d4');
    });
    text(stage.note,512,508,17,'#ffce96');
    ctx.restore();
  };
})();
