const SCENE_DURATION = 22.6;
window.SCENE_DURATION = SCENE_DURATION;
const phases = {cube: 2.2, build: 9.4, refine: 20.4};
const $ = id => document.getElementById(id);
const clamp = (n, low = 0, high = 1) => Math.max(low, Math.min(high, n));
const film = $('film'), stage = $('stage');
stage.innerHTML = `<div id="grass-stage" aria-label="旋转的 Minecraft 草方块"><div id="grass-cube">
    <div class="grass-face grass-front"></div><div class="grass-face grass-back"></div>
    <div class="grass-face grass-left"></div><div class="grass-face grass-right"></div>
    <div class="grass-face grass-top"></div><div class="grass-face grass-bottom"></div>
  </div></div>
  <div id="copy"><div id="eyebrow"></div><h1 id="headline"></h1><div id="subline"></div></div>
  <div id="sourceTag"></div>
  <div id="titleCard"><h1>Tessera <small>晶格</small></h1><p id="subtitle">用三维像素重构物理世界</p></div>
  <div id="line"><i></i></div>`;
let house, houseReady = false;
function fit() { stage.style.transform = 'scale(' + $('screen').clientWidth / 1280 + ')'; }
new ResizeObserver(fit).observe($('screen'));
fit();
function caption(kicker, title, subtitle, source, klass = '') {
  const copy = $('copy'); copy.className = klass; copy.style.opacity = '1';
  $('eyebrow').textContent = kicker; $('headline').textContent = title; $('subline').textContent = subtitle;
  $('sourceTag').textContent = source; $('sourceTag').style.opacity = source ? '1' : '0';
}

function render(t) {
  stage.dataset.shot = t < phases.cube ? 'cube' : t < phases.refine ? 'house' : 'title';
  if (house) house.hidden = true;
  for (const id of ['grass-stage','copy','sourceTag','titleCard']) $(id).style.opacity = '0';
  // The recorded house frames already include their captions and progress line.
  $('line').style.opacity = t < phases.cube || (t < phases.refine && houseReady) ? '1' : '0';
  document.querySelector('#line i').style.width = (100 * t / SCENE_DURATION) + '%';
  if (t < phases.cube) {
    const progress = clamp(t / phases.cube);
    const settle = clamp((t - .12) / .27);
    const eased = settle * settle * (3 - 2 * settle);
    $('grass-stage').style.opacity = String(settle);
    $('grass-cube').style.transform = 'translate(-50%, -50%) translateY(' + (72 * (1 - eased)).toFixed(1) + 'px) rotateX(' + (-24 - 7 * progress).toFixed(1) + 'deg) rotateY(' + (38 + 260 * progress).toFixed(1) + 'deg) scale(' + (.7 + .3 * eased).toFixed(3) + ')';
    caption('所以我们退回到空间最基础的单元', '从一个方块开始', '', '', 'cube');
  } else if (t < phases.build) {
    if (!houseReady) return;
    house.hidden = false;
    caption('开发者朋友们一定能联想到', '《我的世界》', '当然，这样的房间还很粗糙。', '', 'house');
    house.contentWindow.drawAt((t - phases.cube) / (phases.build - phases.cube) * 8.25);
  } else if (t < phases.refine) {
    if (!houseReady) return;
    house.hidden = false;
    if (t < 13.25) caption('但如果方块不再固定大小，', '而是可以\n原位再分，\n甚至无限再分？', '', '', 'house');
    else caption('我们把空间拆解成', '可细分的\n立方体和像素', '一种全新的轻量空间表示方式就诞生了。', '', 'house');
    const textFade = clamp((t - 16.75) / .65);
    $('copy').style.opacity = String(1 - textFade * textFade * (3 - 2 * textFade));
    house.contentWindow.drawAt(8.25 + clamp((t - phases.build) / 6.7) * 8.25);
  } else {
    $('titleCard').style.opacity = '1'; $('subtitle').style.visibility = 'visible';
  }
}

async function loadHouse() {
  if (location.protocol === 'file:') return;
  try {
    const response = await fetch('./house-source.json');
    if (!response.ok || !response.headers.get('content-type')?.includes('application/json')) return;
    const {src} = await response.json();
    if (!src) return;
    house = document.createElement('iframe');
    house.id = 'house';
    house.title = 'Minecraft 方块小屋与室内细化';
    house.hidden = true;
    const loaded = new Promise(resolve => house.onload = resolve);
    house.src = src;
    stage.prepend(house);
    await loaded;
    await house.contentWindow.sceneReady;
    if (typeof house.contentWindow.drawAt !== 'function') return;
    const style = house.contentDocument.createElement('style');
    style.textContent = '#copy,#lower,#timebar{visibility:hidden!important}';
    house.contentDocument.head.appendChild(style);
    houseReady = true;
    render(film.currentTime);
  } catch { /* The bundled house footage remains available. */ }
}

window.drawAt = async function(input) {
  const t = clamp(Number(input) || 0, 0, SCENE_DURATION);
  render(t);
  if (Math.abs(film.currentTime - t) > .0001) film.currentTime = t;
  if (film.seeking) await new Promise(resolve => film.addEventListener('seeked', resolve, {once:true}));
};
let frameId;
function animate() {
  render(film.currentTime);
  if (!film.paused) frameId = requestAnimationFrame(animate);
}
film.addEventListener('play', () => { cancelAnimationFrame(frameId); animate(); });
film.addEventListener('seeked', () => render(film.currentTime));
film.addEventListener('pause', () => render(film.currentTime));
render(0);
window.sceneReady = film.readyState >= 2 ? Promise.resolve() : new Promise((resolve, reject) => {
  film.addEventListener('loadeddata', resolve, {once:true});
  film.addEventListener('error', () => reject(new Error('无法读取同目录包中的我的世界视频')), {once:true});
});
loadHouse();
