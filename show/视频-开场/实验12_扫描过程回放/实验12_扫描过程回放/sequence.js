// A single clock owns the teaser, iPhone clip, and scan replay.
(() => {
  const root = document.documentElement;
  const params = new URLSearchParams(location.search);
  const status = document.getElementById('sequence-status');
  const loadViewer = () => import('./viewer.js?v=unified-1').catch(error => {
    status.textContent = '扫描页面载入失败：' + error.message;
    status.hidden = false;
  });
  if (!root.classList.contains('sequence-active')) { loadViewer(); return; }

  const TEASER_SECONDS = 8;
  const IPHONE_SECONDS = 5;
  const SCAN_SECONDS = 30;
  const SCAN_START = TEASER_SECONDS + IPHONE_SECONDS;
  const TOTAL_SECONDS = SCAN_START + SCAN_SECONDS;
  const introLayer = document.getElementById('intro-layer');
  const introFrame = document.getElementById('intro-frame');
  const slider = document.getElementById('time');
  const playButton = document.getElementById('play');
  const speed = document.getElementById('speed');
  const chapterButtons = [...document.querySelectorAll('[data-master-start]')];
  const requestedTime = Number(params.get('t'));
  const initialTime = params.has('t') && Number.isFinite(requestedTime) ? requestedTime :
    params.get('skipVoxel') === '1' ? TEASER_SECONDS : 0;
  const autoplay = params.get('autoplay') === '1' ||
    (!params.has('t') && params.get('autoplay') !== '0' &&
      !matchMedia('(prefers-reduced-motion: reduce)').matches);
  let time = Math.max(0, Math.min(TOTAL_SECONDS, initialTime));
  let playing = false, viewerReady = false, introReady = false, introError = '', lastFrame = 0;
  let lastIntroPosition = NaN;

  function showStatus(message) {
    status.textContent = message;
    status.hidden = !message;
  }
  function setPlaying(next) {
    playing = next;
    playButton.textContent = next ? '❚❚ 暂停' : '▶ 播放';
  }
  function clock(seconds) {
    return String(Math.floor(seconds / 60)).padStart(2, '0') + ':' +
      String(Math.floor(seconds % 60)).padStart(2, '0');
  }
  function seek(next) {
    time = Math.max(0, Math.min(TOTAL_SECONDS, next));
    const previousPhase = root.dataset.sequence;
    const phase = time < TEASER_SECONDS ? 'teaser' : time < SCAN_START ? 'iphone' : 'scan';
    root.dataset.sequence = phase;
    introLayer.classList.toggle('active', phase === 'iphone');
    if (phase === 'iphone') {
      if (introReady) {
        const local = time - TEASER_SECONDS;
        // The original WebGL promo is expensive to seek. User scrubs are exact;
        // while playing, ten visual updates per second are enough for five seconds.
        if (!playing || previousPhase !== 'iphone' || !Number.isFinite(lastIntroPosition) ||
            Math.abs(local - lastIntroPosition) >= 0.1 || local >= IPHONE_SECONDS - 0.01) {
          introFrame.contentWindow.introClip.seek(local);
          lastIntroPosition = local;
        }
        showStatus('');
      } else showStatus(introError || '正在载入 iPhone 片头…');
      document.getElementById('stage-name').textContent = 'iPhone 空间扫描';
      document.getElementById('stage-step').textContent = '视觉示意';
    } else if (viewerReady) {
      lastIntroPosition = NaN;
      if (phase === 'teaser') {
        window.replayViewer.seekTeaser(time);
        document.getElementById('stage-name').textContent = '结果预告';
        document.getElementById('stage-step').textContent = '扫描表面 → 彩色体素';
      } else window.replayViewer.seekScan(time - SCAN_START);
      showStatus('');
    } else showStatus('正在准备扫描房间…');

    slider.value = String(time);
    document.getElementById('time-label').value = clock(time) + ' / ' + clock(TOTAL_SECONDS);
    chapterButtons.forEach((button, index) => {
      const start = Number(button.dataset.masterStart);
      const nextStart = index + 1 < chapterButtons.length ?
        Number(chapterButtons[index + 1].dataset.masterStart) : TOTAL_SECONDS;
      button.classList.toggle('current', time >= start && time < nextStart);
      button.classList.toggle('complete', time >= nextStart);
    });
  }
  function tick() {
    const now = performance.now();
    const delta = Math.min(0.5, (now - lastFrame) / 1000 || 0);
    lastFrame = now;
    if (!playing || !viewerReady) return;
    if (time >= TEASER_SECONDS && time < SCAN_START && !introReady) {
      if (introError) seek(SCAN_START);
      return;
    }
    const next = Math.min(TOTAL_SECONDS, time + delta * Number(speed.value));
    if (time < TEASER_SECONDS && next >= TEASER_SECONDS && !introReady) {
      seek(TEASER_SECONDS);
      return;
    }
    seek(next);
    if (next >= TOTAL_SECONDS) setPlaying(false);
  }

  window.addEventListener('scan-replay-ready', () => {
    viewerReady = !!window.replayViewer;
    seek(time);
    if (autoplay) setPlaying(true);
  }, { once: true });
  window.addEventListener('scan-replay-error', event =>
    showStatus('扫描回放载入失败：' + event.detail));
  window.addEventListener('message', event => {
    if (event.origin !== location.origin || event.source !== introFrame.contentWindow) return;
    if (event.data?.type === 'ar005-intro-ready') {
      introReady = true;
      if (time >= TEASER_SECONDS && time < SCAN_START) seek(time);
    }
    if (event.data?.type === 'ar005-intro-error') {
      introError = 'iPhone 片头载入失败：' + event.data.message;
      showStatus(introError);
    }
  });
  playButton.addEventListener('click', () => {
    if (time >= TOTAL_SECONDS) seek(0);
    setPlaying(!playing);
  });
  document.getElementById('step-back').addEventListener('click', () => {
    setPlaying(false);
    seek(0);
  });
  slider.addEventListener('input', () => {
    setPlaying(false);
    seek(Number(slider.value));
  });
  slider.addEventListener('pointerdown', () => root.classList.add('scrubbing'));
  window.addEventListener('pointerup', () => root.classList.remove('scrubbing'));
  chapterButtons.forEach(button => button.addEventListener('click', () => {
    setPlaying(false);
    seek(Number(button.dataset.masterStart));
  }));
  document.addEventListener('keydown', event => {
    if (event.code !== 'Space' || ['INPUT', 'BUTTON', 'SELECT'].includes(event.target.tagName)) return;
    event.preventDefault();
    setPlaying(!playing);
  });
  document.addEventListener('visibilitychange', () => {
    lastFrame = performance.now();
    if (document.hidden) setPlaying(false);
  });

  slider.max = String(TOTAL_SECONDS);
  slider.step = '0.05';
  seek(time);
  loadViewer();
  introFrame.src = 'ar005-depth-5s.html?embedded=1&standby=1&v=unified-1';
  lastFrame = performance.now();
  setInterval(tick, 50);
})();
