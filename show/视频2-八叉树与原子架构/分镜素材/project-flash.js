// Frames from the cut of the project's native flash export, packed for frame-accurate seeks.
(() => {
  const fps=15, columns=3, rows=5;
  const sheets=Array.from({length:8},()=>new Image());
  const ready=Promise.all(sheets.map((image,i)=>new Promise((resolve,reject)=>{
    image.onload=resolve;
    image.onerror=reject;
    image.src=new URL('分镜素材/project-flash-'+String(i+1).padStart(2,'0')+'.jpg',document.baseURI).href;
  }))).then(()=>{
    window.dispatchEvent(new Event('boardassetready'));
  });
  function draw(ctx,seconds){
    const frame=Math.max(0,Math.min(sheets.length*fps-1,Math.floor(seconds*fps+1e-8)));
    const sheet=sheets[Math.floor(frame/fps)];
    if(!sheet.complete || !sheet.naturalWidth)return;
    const slot=frame%fps, w=sheet.naturalWidth/columns, h=sheet.naturalHeight/rows;
    ctx.drawImage(sheet,(slot%columns)*w,Math.floor(slot/columns)*h,w,h,0,0,960,540);
  }
  window.projectFlash={ready,draw,duration:sheets.length*columns*rows/fps};
})();
