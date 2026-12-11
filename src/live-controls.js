import { createViewerId } from './service.js';

function fileName(channel, extension) {
  const now = new Date();
  const stamp = new Date(now.getTime() - now.getTimezoneOffset() * 60000)
    .toISOString().slice(0, 19).replace(/[T:]/g, '-');
  return channel + '_' + stamp + '.' + extension;
}

function save(blob, name) {
  const link = document.createElement('a');
  link.href = URL.createObjectURL(blob);
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 60000);
}

export function liveControls(image, api) {
  const tools = document.createElement('div');
  tools.className = 'live-tools';
  tools.hidden = true;
  tools.innerHTML = `
    <div class="live-actions">
      <button type="button" class="outline snapshot">截图</button>
      <button type="button" class="outline live-record" aria-pressed="false">开始录制</button>
      <button type="button" class="outline ptz-toggle" aria-expanded="false">云台控制</button>
      <output class="capture-note"></output>
    </div>
    <div class="ptz-panel" hidden>
      <div class="ptz-pad" role="group" aria-label="云台方向">
        <button type="button" data-dir="up" aria-label="向上">↑</button>
        <button type="button" data-dir="left" aria-label="向左">←</button>
        <button type="button" data-dir="right" aria-label="向右">→</button>
        <button type="button" data-dir="down" aria-label="向下">↓</button>
      </div>
      <div class="ptz-settings">
        <label>每次转动 <select aria-label="每次转动角度">
          <option value="1">1°</option><option value="5" selected>5°</option>
          <option value="10">10°</option><option value="15">15°</option><option value="30">30°</option>
        </select></label>
        <output></output>
        <small>双镜头设备仅转动云台镜头</small>
      </div>
    </div>`;
  image.closest('.monitor').querySelector('.monitor-foot').after(tools);
  function warnOnLeave(event) {
    event.preventDefault();
    event.returnValue = '';
  }

  const snapshot = tools.querySelector('.snapshot');
  const record = tools.querySelector('.live-record');
  const note = tools.querySelector('.capture-note');
  const toggle = tools.querySelector('.ptz-toggle');
  const panel = tools.querySelector('.ptz-panel');
  const status = panel.querySelector('output');
  const directions = panel.querySelectorAll('[data-dir]');
  let channel, recorder, session = 0;

  function frame() {
    if (!image.naturalWidth || !image.naturalHeight) throw Error('等待实时画面，请稍后重试');
    const canvas = document.createElement('canvas');
    canvas.width = image.naturalWidth;
    canvas.height = image.naturalHeight;
    canvas.getContext('2d').drawImage(image, 0, 0);
    return canvas;
  }

  snapshot.onclick = () => {
    const current = session;
    const name = fileName(channel, 'jpg');
    try {
      frame().toBlob(blob => {
        if (blob) save(blob, name);
        if (session === current && !recorder) note.textContent = blob ? '已发起截图下载' : '截图失败';
      }, 'image/jpeg', 0.95);
    } catch (error) { note.textContent = error.message; }
  };

  function finish() {
    if (!recorder || recorder.stopping) return;
    recorder.stopping = true;
    record.disabled = true;
    note.textContent = '正在保存录像…';
    // A channel change can happen before FFmpeg has returned its MP4 header.
    if (recorder.ready) stopStream(recorder);
  }

  function stopStream(job) {
    job.deadline = setTimeout(() => job.controller.abort(), 12000);
    api.stopLive(job.request).catch(() => job.controller.abort());
  }

  record.onclick = async () => {
    if (recorder) { finish(); return; }
    const current = session;
    const name = fileName(channel, 'mp4');
    const job = { request: { channel, viewer: createViewerId() }, controller: new AbortController() };
    recorder = job;
    window.addEventListener('beforeunload', warnOnLeave);
    record.textContent = '停止并保存';
    record.setAttribute('aria-pressed', 'true');
    note.textContent = '正在连接录像码流…';
    const parts = [];
    const chunks = [];
    let pendingBytes = 0;
    job.deadline = setTimeout(() => job.controller.abort(), 25000);
    let timer, error;
    try {
      const reader = await api.recordLive(job.request, job.controller.signal);
      clearTimeout(job.deadline);
      job.ready = true;
      if (job.stopping) stopStream(job);
      const started = performance.now();
      function updateTime() {
        if (current !== session || job.stopping) return;
        const seconds = Math.floor((performance.now() - started) / 1000);
        note.textContent = '录制中 ' + String(Math.floor(seconds / 60)).padStart(2, '0') +
          ':' + String(seconds % 60).padStart(2, '0');
      }
      updateTime();
      timer = setInterval(updateTime, 1000);
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        chunks.push(value);
        pendingBytes += value.byteLength;
        // Let the browser back long recordings with blob storage instead of retaining every buffer.
        if (pendingBytes >= 4 * 1024 * 1024) {
          parts.push(new Blob(chunks));
          chunks.length = 0;
          pendingBytes = 0;
        }
      }
    } catch (e) {
      error = e;
    } finally {
      clearTimeout(job.deadline);
      clearInterval(timer);
      window.removeEventListener('beforeunload', warnOnLeave);
      recorder = null;
      record.disabled = false;
      record.textContent = '开始录制';
      record.setAttribute('aria-pressed', 'false');
    }
    const file = new Blob([...parts, ...chunks], { type: 'video/mp4' });
    // FFmpeg writes the track descriptions before the first media fragment.
    const header = await file.slice(0, 65536).text();
    const mediaStart = header.indexOf('mdat');
    if (mediaStart < 0) {
      if (current === session) note.textContent = error?.name === 'AbortError' ? '录制连接超时，请重试' : (error?.message || '未录到画面，请重试');
      return;
    }
    save(file, name);
    if (current !== session || recorder) return;
    if (error || !job.stopping) note.textContent = '录制中断，已尝试保存已录部分';
    else note.textContent = header.slice(0, mediaStart).includes('soun') ? '已下载含音轨的 MP4' : '录像源没有音轨，已下载静音视频';
  };

  async function ptz(direction) {
    const current = session;
    const degrees = Number(panel.querySelector('select').value);
    directions.forEach(button => { button.disabled = true; });
    status.textContent = direction ? '正在发送指令…' : '正在读取云台状态…';
    try {
      const result = direction
        ? await api.rtspAction(channel, 'ptz/move', { direction, degrees })
        : await api.rtspAction(channel, 'ptz/status', {});
      if (session !== current) return;
      status.textContent = direction ? '已发送 ' + degrees + '° 转动指令' :
        (result.moving ? '云台转动中' : '云台就绪');
    } catch (error) {
      if (session === current) status.textContent = error.message;
    } finally {
      if (session === current) directions.forEach(button => { button.disabled = false; });
    }
  }
  directions.forEach(button => { button.onclick = () => ptz(button.dataset.dir); });
  toggle.onclick = () => {
    panel.hidden = !panel.hidden;
    toggle.setAttribute('aria-expanded', String(!panel.hidden));
    if (!panel.hidden) ptz();
  };

  return function setChannel(id) {
    finish();
    session++;
    channel = id;
    tools.hidden = !id;
    panel.hidden = true;
    toggle.setAttribute('aria-expanded', 'false');
    record.disabled = Boolean(recorder);
    note.textContent = '';
  };
}
