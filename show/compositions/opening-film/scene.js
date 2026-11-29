import {createIntro} from './intro.js';
import {createMinecraft} from './minecraft.js';
import {createFinale,seatMeasure,gridReadout} from './finale.js';
import captions from './captions.json';
import calls from './assets/table/trace.json';

const $=id=>document.getElementById(id);
const intro=createIntro($('diagram'));
const minecraft=createMinecraft($('minecraft'));
const finale=createFinale($('matrix'));
$('seat-height').textContent=seatMeasure.height.toFixed(3)+' m';
$('seat-grid-count').textContent='约 '+seatMeasure.cells.toFixed(1)+' 个细网格';
$('seat-grid-step').textContent='每格 '+seatMeasure.pitch.toFixed(3)+' m';
const ease=(t,start,end)=>{const p=Math.min(1,Math.max(0,(t-start)/(end-start)));return p*p*(3-2*p);};
const fade=(el,alpha)=>{el.style.opacity=String(alpha);el.style.visibility=alpha>0?'visible':'hidden';};
const finaleStart=24;
let last=NaN;
let queryIndex=-1;
const boxCall=calls.calls.find(c=>c.tool==='solidworks_bounding_box' && c.result.status==='ok');
const massCall=calls.calls.find(c=>c.tool==='solidworks_mass_properties' && c.result.status==='ok');
function showQuery(t){
  const i=t<10.35?0:1;
  if(i===queryIndex)return;
  queryIndex=i;
  const call=[boxCall,massCall][i];
  $('tool-name').textContent=call.tool;
  const input={response_format:call.arguments.params.response_format};
  $('tool-input').textContent=JSON.stringify(input,null,2);
  const r=call.result;
  $('call-status').textContent=i===0?'制图桌的外形尺寸':'制图桌的体积和表面积';
  $('tool-output').textContent=i===0?'{\n  "units": "'+r.units+'",\n  "size_mm": ['+r.size_mm.join(', ')+']\n}':JSON.stringify({volume_mm3:r.volume_mm3,surface_area_mm2:r.surface_area_mm2},null,2);
}

function draw(t){
  if(t===last)return;
  last=t;
  const first=t<15.45;
  if(first)intro.draw(t);
  else for(const id of ['diagram','relay','hole-annotation','cad-id'])fade($(id),0);
  if(first && t<6.54){$('diagram').style.visibility='visible';$('cad-id').style.visibility='visible';}
  if(first && t>=6.04){$('relay').style.visibility='visible';showQuery(t);}

  const fly=ease(t,16.78,17.47);
  const cubeAlpha=ease(t,14.88,16.04)*(1-ease(t,16.88,17.47));
  fade($('cube-stage'),cubeAlpha);
  if(cubeAlpha>0){
    const scale=(.16+.84*ease(t,14.88,16.20))*(1-.79*fly);
    const angle=29+21*ease(t,14.94,16.78)+7*fly;
    $('cube').style.transform='translate(-50%,-50%) translate(0,'+Math.round(33*fly)+'px) rotateX(-22deg) rotateY('+angle+'deg) scale('+scale+')';
  }
  const local=t-finaleStart;
  const building=ease(t,16.90,17.42)*(1-ease(local,.08,1.55));
  fade($('minecraft'),building);
  // Keep the first subdivision on its spoken cue. Compress the subsequent
  // build to the registered end frame, then hold it under the matrix dissolve.
  const houseTime=t<=21.95?t:Math.min(30.35,21.95+(t-21.95)*(30.35-21.95)/(24.00-21.95));
  if(building>0)minecraft.draw(houseTime);
  const mid=ease(t,17,17.65)*(1-ease(t,21.4,21.85))+ease(t,22.0,22.28)*(1-ease(t,23.08,23.67));
  fade($('middle-copy'),mid);
  $('middle-key').textContent=t<22?'方块构建':'递归细分';
  $('middle-title').textContent=t<22?'《我的世界》':'方块原位再分';

  fade($('matrix'),local>=0?1:0);
  if(local>=0)finale.draw(local);
  fade($('axes'),ease(local,1.7,2.5)*(1-ease(local,5.6,6.4)));
  const read=ease(local,5.7,6.4);
  fade($('readout'),read);
  const measure=ease(local,9.82,10.32);
  fade($('seat-ruler'),measure);fade($('seat-readout'),measure);
  if(read>0){
    const {level,side,index}=gridReadout(local);
    $('level').textContent='L'+level;$('side').textContent=side.toFixed(3)+' m';$('cell').textContent='('+index.join(', ')+')';
    $('search-title').textContent=local<8.6?'房间布局':local>=9.82?'椅子座高':'椅子细节';
  }
  const caption=captions.find(c=>t>=c.start && t<c.end);
  $('subtitle').classList.toggle('beside-ruler',local>=9.82);
  fade($('subtitle'),caption?1:0);
  if(caption)$('subtitle-copy').textContent=caption.text;
}
window.drawFrame=draw;
window.addEventListener('hf-seek',e=>{if(Number.isFinite(e.detail?.time))draw(e.detail.time);});
window.filmReady=Promise.all([document.fonts.ready,minecraft.ready,$('cad-window').decode()]).then(()=>{
  const t=Number.isFinite(last)?last:0;last=NaN;draw(t);
});
window.__hf=window.__hf||{};
window.__hf.buildReady=window.__hf.buildReady||{};
window.__hf.buildReady.opening=window.filmReady;
draw(0);
