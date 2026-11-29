(() => {
  const shots = [
    {id:'tree',tab:'一格与八叉树',render:'drawHandoff',
     stops:[[0,'从椅面进入一格'],[.34,'切过中心，长出八枝'],[.68,'在同一子格内再分'],[.95,'节点的包围盒与子节点']]},
    {id:'features',tab:'从对象到接口',render:'drawFeatureStory',
     stops:[[.415,'读翼根两侧的源面'],[.55,'按根环拆出七件'],[.82,'只细化三个接口'],[.98,'读取一格内的原表面']]},
    {id:'composition',tab:'原子操作与投影',render:'drawCompositionShot',
     stops:[[.08,'遍历 · 找相关格'],[.16,'细化 · 一格分八'],[.25,'裁面 · 取格内面片'],[.45,'组合操作，改变参数'],[.72,'截面沿 −Z 落到台面'],[.98,'截面覆盖区域取并集']]},
    {id:'access',tab:'MCP、Skill 与三位 AI',render:'drawAccessShot',
     stops:[[0,'从投影回到工具架构'],[.18,'MCP 工具接口与 Skill'],[.305,'解题 AI 调用工具'],[.54,'编排对齐与测距'],[.74,'读取几何层级'],
       [.81,'规划导入 AI 列清单'],[.85,'解题 AI 提交工程步骤'],[.89,'复核 AI（防假成功）']]}
  ];
  let duration=0;
  shots.forEach((shot,i)=>{
    const voice=window.episodeVoice[i];
    shot.seconds=voice.seconds;shot.start=duration;shot.cues=voice.cues;
    duration=Math.round((duration+voice.seconds)*1000)/1000;
    shot.marks=[[0,0],...voice.cues.map(cue=>[cue.start,cue.p]),[voice.seconds,1]];
  });
  // The three verbs form individual beats inside two continuous spoken phrases.
  // Retain their natural delivery while landing each light pulse on its own verb.
  const searchSpeed=2.5;
  const workbenchStart=window.projectFlash.duration/searchSpeed,workbenchLength=3.5;
  const workbenchIn=shots[1].start+workbenchStart;
  shots[1].marks=[[0,0],[.25,.015],[workbenchStart,.25],[6.7,.405],[10.9481,.66],[14.10,.84],[15.35,.926],[17.7,1]];
  shots[3].marks=[[0,0],[.30,.06],[1.6,.18],[3.0,.285],[4.893,.305],
    [6.12,.397],[6.61,.50],[6.862,.54],[7.564,.69],[8.044,.74],[9.334,.80],
    ...shots[3].cues.slice(5).map(cue=>[cue.start,cue.p]),[shots[3].seconds,1]];
  shots[2].marks=[[0,0],[.18,.006],[2.419,.025],[4.17,.052],[4.79,.12],
    [5.42,.197],[7.38,.274],[7.581,.29],[11.85,.402],[15.685,.495],
    [16.335,.52],[17.82,.61],[18.02,.64],[21.373,.897],[21.693,.917],[22.654,.983],[23.4,1]];
  // Map the audio clock to shot progress. The inverse is used by the evidence buttons.
  function interpolate(marks,value,axis) {
    for (let i=1;i<marks.length;i++) {
      const a=marks[i-1],b=marks[i];
      if(value<=b[axis]){
        const u=Math.max(0,(value-a[axis])/(b[axis]-a[axis]));
        return a[1-axis]+(b[1-axis]-a[1-axis])*u;
      }
    }
    return marks[marks.length-1][1-axis];
  }
  function locate(time){
    const t=Math.max(0,Math.min(duration,time));
    let i=shots.findIndex((s,j)=>j===shots.length-1 || t<shots[j+1].start);
    const shot=shots[i],local=Math.round((t-shot.start)*1e9)/1e9;
    return {index:i,shot,local,p:interpolate(shot.marks,local,0),cue:shot.cues.find(c=>local>=c.start&&local<c.end)};
  }
  const toTime = (index,p) => shots[index].start+interpolate(shots[index].marks,p,1);
  const flash=window.projectFlash;
  const flashStops=[[.45,'原工程 · 五个包围框'],[1.9,'列出候选部件'],[2.9,'检查 B001 连通分量'],
    [4.65,'读取火箭源面'],[5.9,'体素火箭出现'],[7.3,'在平台上定位箭体']];
  const replayStops=[[0,'实际的 AI 操作回放'],[.46,'整箭绕竖轴转正'],[1.48,'平移到槽口上方'],
    [2.48,'垂直下降入槽'],[3.39,'透视检查三个插脚']];
  const footageStops=[...flashStops.map(([t,label])=>[t/searchSpeed,label]),
    ...replayStops.map(([t,label])=>[workbenchStart+t,label])];
  shots[1].stops.unshift(...footageStops.map(([seconds,label])=>[locate(shots[1].start+seconds).p,label]));
  function drawGlobal(ctx,w,h,time) {
    const {index,shot,local,p,cue}=locate(time);
    ctx.save();
    const s=Math.min(w/960,h/540),x=(w-960*s)/2,y=(h-540*s)/2;
    const bg=ctx.createRadialGradient(.49*w,.42*h,0,.5*w,.48*h,w*.70);
    bg.addColorStop(0,'#17262c');bg.addColorStop(.53,'#0d171d');bg.addColorStop(1,'#080d12');
    ctx.fillStyle=bg;ctx.fillRect(0,0,w,h);
    ctx.translate(x,y);ctx.scale(s,s);
    // Keep room for the spoken line while preserving every figure's native aspect ratio.
    const replay=index===1 && time<workbenchIn;
    const workbench=time>=workbenchIn && time<workbenchIn+workbenchLength;
    if(index===0)window[shot.render](ctx,960,540,p);
    else if(!replay && !workbench){
      ctx.save();ctx.translate(20,-1);window[shot.render](ctx,920,517.5,p);ctx.restore();
    }
    if(replay)flash.draw(ctx,local*searchSpeed);
    // Hold the outgoing diagram for a brief dissolve. Shot four animates its own
    // transition using the very same graph as the preceding shot.
    if ((index===1 || index===2) && local<.35) {
      if (!shot.transitionFrame) {
        const still=document.createElement('canvas');
        still.width=1920;still.height=1080;
        drawGlobal(still.getContext('2d'),still.width,still.height,shot.start-.001);
        shot.transitionFrame=still;
      }
      const t=local/.35;
      ctx.save();ctx.globalAlpha=1-t*t*(3-2*t);ctx.drawImage(shot.transitionFrame,0,0,960,540);ctx.restore();
    }
    if(cue && !workbench){
      ctx.font='500 19px "Field Sans","Microsoft YaHei",sans-serif';
      const text=cue.text;
      const width=ctx.measureText(text).width;
      ctx.fillStyle='rgba(6,11,15,.91)';ctx.fillRect((960-width)/2-12,502,width+24,30);
      ctx.fillStyle='#f0f5f0';ctx.textAlign='center';ctx.textBaseline='middle';ctx.fillText(text,480,516.5);
    }
    ctx.restore();
  }
  const invalidateStills=()=>shots.forEach(shot=>{shot.transitionFrame=null;});
  window.addEventListener('boardassetready',invalidateStills);
  document.fonts.ready.then(invalidateStills);
  async function prepareMedia(media){
    if(location.protocol!=='file:'){
      // A static server without byte ranges cannot seek through the native WebM.
      const response=await fetch(media.src);
      if(!response.ok)throw Error('素材载入失败');
      const url=URL.createObjectURL(await response.blob());
      media.src=url;
      window.addEventListener('pagehide',event=>{if(!event.persisted)URL.revokeObjectURL(url);});
    }
    if(media.readyState<1)await new Promise((resolve,reject)=>{
      media.addEventListener('loadedmetadata',resolve,{once:true});
      media.addEventListener('error',reject,{once:true});
      media.load();
    });
  }
  // The original workbench recording fills the viewport at its native aspect ratio.
  // Keep it on the same clock as the canvas for scrubbing and real-time playback.
  function syncWorkbench(video,time,playing){
    const local=time-workbenchIn;
    const visible=local>=0 && local<workbenchLength;
    video.hidden=!visible;
    if(!visible){if(!video.paused)video.pause();return;}
    if(video.readyState<1)return;
    if(Math.abs(video.currentTime-local)>(playing ? .18 : .012))video.currentTime=local;
    if(playing && video.paused)video.play().catch(()=>{});
    if(!playing && !video.paused)video.pause();
  }
  window.episode2={shots,duration,locate,toTime,drawGlobal,syncWorkbench,prepareMedia};
})();
