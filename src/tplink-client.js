import { liveControls } from './live-controls.js';
import { createCameraService, createViewerId } from './service.js';

import { playDirect, supportsDirect } from './direct-playback.js';

const api = createCameraService();
const $ = id => document.getElementById(id);
const setLiveChannel = liveControls($('live'), api);
const shanghai = { timeZone: 'Asia/Shanghai' };
const time = new Intl.DateTimeFormat('en-GB', { ...shanghai, timeStyle: 'medium' });
const day = new Intl.DateTimeFormat('sv-SE', { ...shanghai, year: 'numeric', month: '2-digit', day: '2-digit' });
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
let devices = [], selected, editing, mode = 'live', view = 0, query = 0;
let viewer = '', prepared, activeEntry, dayStart = 0, entries = [], listPage = 0;
let dragging = false, marksSource, direct;
$('day').value = day.format(new Date());

function message(text = '') {
  $('error').textContent = text;
  $('error').hidden = !text;
}

function screen(text, status = text) {
  $('empty').hidden = !text;
  $('screen-label').textContent = text;
  $('signal').textContent = status;
  $('signal').classList.toggle('active', !text);
}

// Capture the SD player's output so the saved file starts at the viewed frame,
// even when a direct stream has already fetched several seconds ahead.
const player = $('video');
const captureStream = player.captureStream || player.mozCaptureStream;
const recordType = window.MediaRecorder && [
  'video/mp4;codecs=avc1,mp4a.40.2', 'video/mp4;codecs=avc1,opus',
  'video/mp4;codecs=vp9,opus', 'video/mp4',
].find(type => MediaRecorder.isTypeSupported(type));
let capture = null;

function recordControls() {
  const button = $('record-playback');
  const showButton = Boolean(activeEntry && !player.hidden && player.readyState >= 2);
  button.hidden = !showButton;
  $('record-bar').hidden = mode !== 'sd' || (!showButton && $('record-file').hidden);
  button.textContent = capture ? '停止并保存' : '录制当前回放';
  button.setAttribute('aria-pressed', String(Boolean(capture)));
  button.disabled = capture ? capture.state === 'inactive' :
    !captureStream || !recordType || player.paused || player.ended || player.readyState < 2;
}

function finishCapture() {
  if (capture && capture.state !== 'inactive') {
    capture.stop();
    $('record-status').textContent = '正在生成文件…';
    recordControls();
  }
}

function warnOnLeave(event) {
  event.preventDefault();
  event.returnValue = '';
}

$('record-playback').onclick = () => {
  if (capture) { finishCapture(); return; }
  if (!activeEntry || mode !== 'sd' || player.paused) return;
  const stamp = (activeEntry.item.start + (prepared?.offset || 0) + player.currentTime) * 1000;
  const filename = selected.id + '_' + day.format(stamp) + '_' + time.format(stamp).replaceAll(':', '-');
  const chunks = [];
  let stream;
  try {
    stream = captureStream.call(player);
    if (!stream.getVideoTracks().length) throw Error('回放画面尚未就绪，请播放后重试。');
    if (!stream.getAudioTracks().some(track => track.readyState === 'live')) {
      throw Error('浏览器没有捕获到音轨，请通过「定位 / 下载」保存带声音的片段。');
    }
    const recorder = new MediaRecorder(stream, { mimeType: recordType });
    let failed = false;
    recorder.ondataavailable = event => { if (event.data.size) chunks.push(event.data); };
    recorder.onerror = () => { failed = true; };
    recorder.onstop = () => {
      window.removeEventListener('beforeunload', warnOnLeave);
      stream.getTracks().forEach(track => track.stop());
      capture = null;
      recordControls();
      if (!chunks.length) { $('record-status').textContent = '没有录到画面，请重新录制。'; return; }
      const type = recorder.mimeType || recordType;
      const link = $('record-file');
      if (link.href) URL.revokeObjectURL(link.href);
      link.href = URL.createObjectURL(new Blob(chunks, { type }));
      link.download = filename + '.mp4';
      link.hidden = false;
      recordControls();
      link.click();
      $('record-status').textContent = failed ? '录制中断，已尝试下载已录部分' : '已发起下载';
      if (!failed && type.includes('opus')) {
        $('record-status').textContent = '已下载含 Opus 音轨的 MP4。播放器无声时可通过「定位 / 下载」获取 AAC 版本。';
      }
    };
    recorder.start(1000);
    capture = recorder;
    window.addEventListener('beforeunload', warnOnLeave);
    $('record-file').hidden = true;
    $('record-status').textContent = '正在录制';
  } catch (error) {
    stream?.getTracks().forEach(track => track.stop());
    $('record-status').textContent = '无法录制当前回放。' + error.message;
  }
  recordControls();
};

player.addEventListener('playing', () => {
  if (!activeEntry || mode !== 'sd') return;
  if (!captureStream || !recordType) $('record-status').textContent = '当前浏览器不支持录制 MP4，可通过「定位 / 下载」导出 MP4';
  if (capture?.state === 'paused') {
    capture.resume();
    $('record-status').textContent = '正在录制';
  }
  recordControls();
});
function pauseCapture() {
  if (capture?.state === 'recording') {
    capture.pause();
    $('record-status').textContent = '录制已暂停';
  }
  recordControls();
}
player.addEventListener('pause', pauseCapture);
player.addEventListener('waiting', pauseCapture);
for (const event of ['seeking', 'ended', 'error']) player.addEventListener(event, finishCapture);

function stopDirect() {
  if (!direct) return;
  direct.controller.abort();
  api.stopDirect(direct.viewer).catch(() => {});
  direct = null;
}

function clearPlayer() {
  setLiveChannel(null);
  finishCapture();
  stopDirect();
  $('direct-start').hidden = $('direct-stop').hidden = $('direct-cache').hidden = true;
  $('video').onplaying = null;
  view++;
  if (viewer && selected) {
    const id = viewer;
    viewer = '';
    api.rtspAction(selected.id, 'preview/stop', { viewerId: id }).catch(() => {});
  }
  $('live').removeAttribute('src');
  $('live').hidden = $('stop').hidden = $('start').hidden = true;
  $('video').pause();
  $('video').removeAttribute('src');
  $('video').load();
  $('video').hidden = $('trim').hidden = $('full').hidden = $('clip-link').hidden = true;
  $('clip-state').textContent = '';
  prepared = activeEntry = null;
  recordControls();
  $('part').hidden = $('cache-accept').hidden = $('cache-cancel').hidden = $('gap-next').hidden = true;
  $('video').onloadedmetadata = null;
  $('records').querySelector('[aria-pressed="true"]')?.setAttribute('aria-pressed', false);
  $('export').disabled = false;
  message();
}

async function preview() {
  clearPlayer();
  const v = view;
  if (!selected?.configured) { screen('请先添加摄像机'); return; }
  screen('正在连接实时画面…');
  try {
    await api.rtspAction(selected.id, 'preview/start');
    if (v !== view) return;
    viewer = createViewerId();
    $('live').src = '/api/preview.mjpeg?' + new URLSearchParams({ channel: selected.id, viewer });
    $('live').hidden = $('stop').hidden = false;
    setLiveChannel(selected.id);
    screen('', '实时画面');
  } catch (e) {
    if (v === view) { screen('实时预览未连接'); $('start').hidden = false; message(e.message); }
  }
}

function stopPreview() {
  clearPlayer();
  screen('实时预览已停止', '待机');
  $('start').hidden = !selected?.configured;
}
$('stop').onclick = stopPreview;
$('start').onclick = preview;
$('live').onerror = () => {
  if (viewer) { stopPreview(); message('实时连接已断开，可重新开启预览。'); }
};

function renderDevices() {
  $('devices').replaceChildren();
  for (const dev of devices.filter(d => d.configured)) {
    const b = document.createElement('button');
    b.className = 'device';
    b.setAttribute('aria-pressed', dev.id === selected?.id);
    const contents = document.createElement('span');
    const name = document.createElement('strong'), id = document.createElement('small');
    name.textContent = dev.name;
    id.textContent = dev.id.toUpperCase();
    contents.append(name, id); b.append(contents);
    b.onclick = () => activate(dev, mode);
    $('devices').append(b);
  }
  $('add').disabled = devices.length === 0 || devices.every(d => d.configured);
  $('settings').disabled = !selected;
}

function activate(dev, nextMode) {
  clearPlayer();
  query++;
  selected = dev;
  mode = nextMode;
  recordControls();
  renderDevices();
  $('device-name').textContent = dev?.name || '添加第一台摄像机';
  $('channel-label').textContent = dev?.id.toUpperCase() || '';
  $('live-tab').setAttribute('aria-pressed', mode === 'live');
  $('sd-tab').setAttribute('aria-pressed', mode === 'sd');
  $('library').hidden = mode !== 'sd';
  $('library').parentElement.classList.toggle('sd-mode', mode === 'sd');
  $('timeline').hidden = mode !== 'sd';
  if (mode === 'live') preview();
  else search();
}

$('live-tab').onclick = () => { if (mode !== 'live') activate(selected, 'live'); };
$('sd-tab').onclick = () => { if (mode !== 'sd') activate(selected, 'sd'); };

function showConnectionFields(show) {
  const fields = $('connection');
  fields.hidden = fields.disabled = !show;
  $('change-connection').setAttribute('aria-expanded', String(show));
  $('change-connection').textContent = show ? '沿用已保存的连接' : '更换设备连接';
  const savedPath = editing.configured && (!editing.quality || editing.quality === 'custom') && !show;
  $('quality').querySelector('[value="saved"]').hidden = !savedPath;
  if (show && $('quality').value === 'saved') $('quality').value = 'custom';
  $('custom-path').hidden = $('quality').value !== 'custom';
}

function openSettings(dev) {
  if (!dev) return;
  editing = dev;
  $('config').reset();
  $('quality').value = dev.configured ? (dev.quality === 'custom' ? 'saved' : dev.quality || 'saved') : 'stream1';
  $('change-connection').hidden = !dev.configured;
  showConnectionFields(!dev.configured);
  $('name').value = dev.name;
  $('form-title').textContent = (dev.configured ? '设备设置' : '添加摄像机') + ' · ' + dev.id.toUpperCase();
  $('form-error').hidden = true;
  $('dialog').showModal();
}
$('change-connection').onclick = () => {
  const show = $('connection').hidden;
  if (!show) {
    $('password').value = '';
    if ((!editing.quality || editing.quality === 'custom') && $('quality').value === 'custom' && !$('path').value) $('quality').value = 'saved';
  }
  showConnectionFields(show);
};
$('settings').onclick = () => openSettings(selected);
$('add').onclick = () => openSettings(devices.find(d => !d.configured));
$('cancel').onclick = () => $('dialog').close();
$('dialog').onclose = () => { $('password').value = ''; };
$('quality').onchange = () => { $('custom-path').hidden = $('quality').value !== 'custom'; };
$('config').onsubmit = async e => {
  e.preventDefault();
  const button = e.submitter;
  button.disabled = true;
  try {
    const changes = { name: $('name').value };
    const quality = $('quality').value;
    const path = quality === 'custom' ? $('path').value.trim() : '/' + quality;
    if (!path.startsWith('/') || /[\s#]/.test(path)) throw Error('请输入以 / 开头的有效 RTSP 路径');
    if (!$('connection').disabled) {
      const host = $('host').value.trim();
      if (!/^[a-zA-Z0-9.-]+$/.test(host)) throw Error('请输入设备的 IPv4 地址或主机名');
      changes.url = 'rtsp://' + encodeURIComponent($('user').value) + ':' + encodeURIComponent($('password').value) +
        '@' + host + ':554' + path;
    } else if (quality !== 'saved' && (quality === 'custom' || quality !== editing.quality)) {
      changes.streamPath = path;
    }
    const dev = await api.configureRtsp(editing.id, changes);
    devices = devices.map(d => d.id === dev.id ? dev : d);
    $('dialog').close();
    activate(dev, mode);
  } catch (e) { $('form-error').textContent = e.message; $('form-error').hidden = false; }
  finally { button.disabled = false; }
};

function emptyList(text) {
  const p = document.createElement('p');
  p.className = 'empty-list'; p.textContent = text;
  $('records').replaceChildren(p);
}

function displayTime(stamp) {
  const position = Math.max(0, Math.min(86399, Math.floor(stamp - dayStart)));
  $('seek').value = position;
  const label = time.format((dayStart + position) * 1000);
  $('clock').value = label;
  $('seek').setAttribute('aria-valuetext', label);
}

function drawBands() {
  const bands = document.createDocumentFragment();
  // Draw events last so a short event remains visible on top of continuous footage.
  for (const { item } of [...entries].sort((a, b) => (a.item.event !== 1) - (b.item.event !== 1))) {
    const start = Math.max(dayStart, item.start);
    const end = Math.min(dayStart + 86400, Math.max(item.end, item.start + 1));
    if (end <= start) continue;
    const band = document.createElement('i');
    if (item.event !== 1) band.className = 'event';
    band.style.left = (100 * (start - dayStart) / 86400) + '%';
    band.style.width = (100 * (end - start) / 86400) + '%';
    bands.append(band);
  }
  $('bands').replaceChildren(bands);
}

function renderRows() {
  const [hours, minutes] = ($('from-time').value || '00:00').split(':').map(Number);
  const from = dayStart + hours * 3600 + minutes * 60;
  const filtered = entries.filter(e => Math.max(e.item.end, e.item.start + 1) > from);
  const offset = listPage * 24;
  const page = filtered.slice(offset, offset + 24);
  $('count').textContent = filtered.length + ' 段录像';
  $('page').textContent = page.length ? (offset + 1) + '–' + (offset + page.length) + ' / ' + filtered.length : '';
  $('prev').disabled = !listPage;
  $('next').disabled = offset + page.length >= filtered.length;
  $('records').replaceChildren();
  if (!page.length) emptyList('所选时段没有录像');
  for (const entry of page) {
    const b = document.createElement('button');
    b.className = 'row'; b.setAttribute('aria-pressed', entry === activeEntry);
    b.dataset.token = entry.token;
    const item = entry.item;
    const range = document.createElement('time'), kind = document.createElement('span');
    const size = document.createElement('span'), open = document.createElement('b');
    range.textContent = time.format(item.start * 1000) + ' – ' + time.format(item.end * 1000);
    kind.textContent = item.event === 1 ? '连续录像' : '事件录像';
    size.className = 'size'; size.textContent = (item.size / 1e6).toFixed(1) + ' MB';
    open.textContent = '从头播放 ›'; b.append(range, kind, size, open);
    b.onclick = () => openFromStart(entry);
    $('records').append(b);
  }
}

async function search() {
  clearPlayer();
  const q = ++query;
  entries = []; listPage = 0; dragging = false; marksSource = null;
  screen('选择时刻或录像开始回放', '设备回放');
  $('seek').disabled = $('prev').disabled = $('next').disabled = true;
  $('bands').replaceChildren();
  $('count').textContent = $('page').textContent = '';
  dayStart = Date.parse($('day').value + 'T00:00:00+08:00') / 1000;
  if (!Number.isFinite(dayStart)) { emptyList('请选择录像日期'); return; }
  displayTime(dayStart);
  if (!selected?.configured) { emptyList('请先添加摄像机'); return; }
  emptyList('正在读取全天录像索引…');
  const request = { channel: selected.id, date: $('day').value, filter: $('filter').value };
  const unique = new Map();
  let offset = 0;
  try {
    do {
      const data = await api.sdTimeline({ ...request, offset });
      if (q !== query) return;
      for (const entry of data.items) unique.set(entry.token, entry);
      offset = data.next;
      entries = [...unique.values()].sort((a, b) => a.item.start - b.item.start);
      drawBands(); renderRows();
      if (offset !== null) $('count').textContent = '读取索引 ' + unique.size + ' / ' + data.total;
    } while (offset !== null);
    $('seek').disabled = !entries.length;
    if (!entries.length) screen('当天没有符合条件的录像', 'SD 卡回放');
  } catch (e) {
    if (q !== query) return;
    if (!entries.length) emptyList('读取失败，请重新查询');
    $('count').textContent = '索引未读完 · ' + e.message;
  }
}

$('search').onsubmit = e => { e.preventDefault(); search(); };
$('day').onchange = $('filter').onchange = search;
$('from-time').onchange = () => { listPage = 0; renderRows(); };
$('next').onclick = () => { listPage++; renderRows(); };
$('prev').onclick = () => { listPage--; renderRows(); };

function openFromStart(entry) {
  return supportsDirect() ? openDirect(entry) : openRecording(entry, entry.item.start);
}

function seekTo(at) {
  const covers = e => e && e.item.start <= at && at < Math.max(e.item.end, e.item.start + 1);
  const entry = covers(activeEntry) ? activeEntry :
    entries.find(e => covers(e) && e.item.event === 1) || entries.find(covers);
  if (entry) {
    if (!prepared && (entry !== activeEntry || at === entry.item.start)) openFromStart(entry);
    else openRecording(entry, at);
    return;
  }
  clearPlayer();
  displayTime(at);
  screen('此时无录像', '回放已暂停');
  const next = entries.find(e => e.item.start > at);
  $('gap-next').hidden = !next;
  if (next) $('gap-next').onclick = () => openFromStart(next);
}

$('seek').onpointerdown = () => { dragging = true; };
$('seek').onpointerup = $('seek').onpointercancel = () => { dragging = false; };
$('seek').oninput = () => displayTime(dayStart + $('seek').valueAsNumber);
$('seek').onchange = () => { dragging = false; seekTo(dayStart + $('seek').valueAsNumber); };

async function waitJob(job, v, update) {
  while (job.status === 'processing') {
    if (v !== view) return;
    update(job.stage + (job.percent != null ? ' · ' + job.percent + '%' : ''));
    await delay(900);
    if (v !== view) return;
    job = await api.sdJob(job.id);
  }
  if (v !== view) return;
  if (job.status !== 'completed') throw Error(job.error || '录像处理失败，请重试');
  return job;
}

async function openDirect(entry) {
  clearPlayer();
  activeEntry = entry;
  const v = view;
  direct = { viewer: createViewerId(), controller: new AbortController() };
  const video = $('video');
  $('records').querySelector('[data-token="' + entry.token + '"]')?.setAttribute('aria-pressed', true);
  displayTime(entry.item.start);
  screen('正在读取录像开头…', '从头直接播放');
  $('direct-cache').hidden = $('direct-stop').hidden = false;
  $('direct-stop').textContent = '停止回放';
  $('direct-stop').onclick = () => { clearPlayer(); screen('已停止回放'); };
  $('direct-cache').onclick = () => openRecording(entry,
    Math.min(Math.max(entry.item.start, entry.item.end - 1), entry.item.start + Math.floor(video.currentTime || 0)));
  video.onloadedmetadata = () => {
    if (v !== view) return;
    video.hidden = false;
    screen('', 'SD 卡 · 从头直接播放');
    video.play().catch(() => {});
  };
  try {
    await playDirect(video, { channel: selected.id, ...entry, viewer: direct.viewer }, direct.controller.signal);
  } catch (error) {
    if (v !== view) return;
    clearPlayer();
    screen('直接播放未完成');
    message(error.message || '设备连接已断开');
    $('direct-start').hidden = $('cache-accept').hidden = false;
    $('direct-start').onclick = () => openDirect(entry);
    $('cache-accept').onclick = () => openRecording(entry, entry.item.start);
  }
}

async function openRecording(entry, at, cache = false) {
  if (entry === activeEntry && prepared &&
      Math.floor((at - entry.item.start) / 120) * 120 === prepared.offset) {
    $('video').currentTime = at - entry.item.start - prepared.offset;
    $('video').play().catch(() => {});
    return;
  }
  clearPlayer();
  activeEntry = entry;
  $('records').querySelector('[data-token="' + entry.token + '"]')?.setAttribute('aria-pressed', true);
  displayTime(at);
  const v = view;
  screen('正在准备片段…', 'SD 卡回放');
  try {
    const request = { channel: selected.id, ...entry, at, cache };
    let ready;
    while (v === view) {
      const job = await api.sdSegment(request);
      if (v !== view) return;
      if (job.status === 'confirmation') {
        screen('按时刻定位及下载需临时读取整条录像（' + (job.bytes / 1e6).toFixed(1) + ' MB）', '等待确认');
        $('cache-accept').hidden = $('cache-cancel').hidden = false;
        $('direct-start').hidden = !supportsDirect();
        $('direct-start').onclick = () => openDirect(entry);
        $('cache-cancel').onclick = () => { clearPlayer(); screen('选择时刻或录像开始回放', '已取消缓存'); };
        $('cache-accept').onclick = () => openRecording(entry, at, true);
        return;
      }
      if (job.status === 'waiting') { screen('正在等待片段处理…'); await delay(800); continue; }
      ready = await waitJob(job, v, label => screen(label, '准备回放'));
      if (!ready) return;
      if (ready.kind === 'segment') break;
      // The source download has finished. Request the selected window from the shared cache.
      request.cache = false;
    }
    if (v !== view) return;
    prepared = ready;
    $('full').href = ready.full; $('part').href = ready.download;
    $('part').textContent = ready.duration >= 119.9 ? '下载当前两分钟 ↓' : '下载当前片段（' + Number(ready.duration.toFixed(1)) + ' 秒）↓';
    $('full').hidden = $('part').hidden = $('trim').hidden = $('video').hidden = false;
    if (marksSource !== ready.source) {
      marksSource = ready.source;
      $('in').value = 0; $('out').value = ready.sourceDuration;
    }
    $('in').max = $('out').max = ready.sourceDuration;
    $('duration').textContent = '原录像 ' + ready.sourceDuration.toFixed(2) + ' 秒';
    const start = entry.item.start + ready.offset;
    screen('', time.format(start * 1000) + ' – ' + time.format((start + ready.duration) * 1000));
    $('video').onloadedmetadata = () => {
      if (v !== view) return;
      $('video').currentTime = Math.min(at - start, Math.max(0, ready.duration - 0.05));
      $('video').play().catch(() => {});
    };
    $('video').src = ready.video;
  } catch (e) { if (v === view) { screen('回放准备失败'); message(e.message); } }
}

$('video').ontimeupdate = () => {
  if ((!direct && !prepared) || dragging) return;
  const stamp = activeEntry.item.start + (prepared?.offset || 0) + $('video').currentTime;
  displayTime(stamp);
  if (stamp >= dayStart + 86400 && !$('video').paused) {
    $('video').pause();
    screen('', '当天回放已结束');
  }
};
$('video').onended = () => {
  if (direct) {
    const entry = activeEntry;
    screen('', '录像播放完毕');
    $('direct-stop').textContent = '从头重播';
    $('direct-stop').onclick = () => openDirect(entry);
    return;
  }
  if (!prepared || !activeEntry || dragging) return;
  const item = activeEntry.item;
  const boundary = item.start + prepared.offset + 120;
  const next = Math.min(boundary, Math.max(item.end, item.start + 1));
  if (next < dayStart + 86400) seekTo(next);
  else screen('', '当天回放已结束');
};
$('video').onerror = () => { if (direct) { const entry = activeEntry; clearPlayer(); screen('浏览器无法播放这段录像'); $('cache-accept').hidden = false; $('cache-accept').onclick = () => openRecording(entry, entry.item.start); } else if (prepared) message('浏览器无法读取回放，请重新打开该录像。'); };
function invalidateClip() { $('clip-link').hidden = true; $('clip-state').textContent = ''; }
$('in').oninput = $('out').oninput = invalidateClip;
for (const key of ['in', 'out']) $('mark-' + key).onclick = () => {
  $(key).value = Math.min(prepared.sourceDuration, prepared.offset + Math.round($('video').currentTime * 100) / 100);
  invalidateClip();
};
$('export').onclick = async () => {
  if (!prepared) return;
  const v = view, start = $('in').valueAsNumber, end = $('out').valueAsNumber;
  message(); invalidateClip();
  if (!(0 <= start && start < end && end <= prepared.sourceDuration)) { message('请选择录像范围内的起止点，终点须晚于起点。'); return; }
  $('export').disabled = true;
  try {
    const job = await api.sdClip({ source: prepared.source, start, end });
    const ready = await waitJob(job, v, label => { $('clip-state').textContent = label; });
    if (!ready) return;
    $('clip-link').href = ready.download; $('clip-link').hidden = false;
    $('clip-state').textContent = start.toFixed(2) + '–' + end.toFixed(2) + ' 秒';
  } catch (e) { if (v === view) message(e.message); }
  finally { if (v === view) $('export').disabled = false; }
};
window.addEventListener('pagehide', () => { stopDirect(); if (viewer) api.rtspAction(selected.id, 'preview/stop', { viewerId: viewer }).catch(() => {}); });
$('exports-close').onclick = () => $('exports-dialog').close();
$('exports-open').onclick = async () => {
  $('exports-dialog').showModal();
  const list = $('exports-list');
  list.textContent = '正在读取…';
  try {
    const jobs = await api.getExports();
    list.textContent = jobs.length ? '' : '暂无剪辑导出记录';
    for (const job of jobs) {
      const row = document.createElement('p');
      row.className = 'export-entry';
      row.append(job.filename);
      if (job.downloadUrl) {
        const link = document.createElement('a');
        link.textContent = '下载 MP4';
        link.href = job.downloadUrl;
        row.append(link);
      } else {
        row.append(job.status === 'failed' ? ' · 导出失败' : ' · 处理中');
      }
      list.append(row);
    }
  } catch (e) { list.textContent = e.message; }
};

$('exports-open').disabled = false;

try {
  devices = await api.getRtsp();
  activate(devices.find(d => d.configured), 'live');
} catch (e) { screen('无法连接摄像机服务'); message(e.message); }
