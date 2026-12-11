import { liveControls } from './live-controls.js';
import { createCameraService, createViewerId } from './service.js';

const api = createCameraService();
const viewers = new Map();
function tile(dev) {
  const el = document.querySelector('#tile').content.firstElementChild.cloneNode(true);
  const img = el.querySelector('img'), hint = el.querySelector('span'), toggle = el.querySelector('button');
  const setLiveChannel = liveControls(img, api);
  el.querySelector('strong').textContent = dev.name;
  img.alt = dev.name + '实时画面';
  hint.textContent = dev.configured ? '待机' : '尚未设置设备';
  toggle.disabled = !dev.configured;
  function detach() {
    setLiveChannel(null);
    const viewerId = viewers.get(dev.id);
    viewers.delete(dev.id);
    img.hidden = true;
    img.removeAttribute('src');
    toggle.textContent = '开启预览';
    if (viewerId) api.rtspAction(dev.id, 'preview/stop', { viewerId }).catch(() => {});
  }
  img.onerror = () => {
    if (viewers.has(dev.id)) { detach(); hint.textContent = '连接中断，可重新开启'; }
  };
  toggle.onclick = async () => {
    if (viewers.has(dev.id)) { detach(); hint.textContent = '待机'; return; }
    toggle.disabled = true;
    hint.textContent = '正在连接…';
    try {
      await api.rtspAction(dev.id, 'preview/start');
      const viewer = createViewerId();
      viewers.set(dev.id, viewer);
      img.src = '/api/preview.mjpeg?' + new URLSearchParams({ channel: dev.id, viewer });
      img.hidden = false;
      hint.textContent = '';
      setLiveChannel(dev.id);
      toggle.textContent = '停止预览';
    } catch (e) { hint.textContent = e.message; }
    finally { toggle.disabled = false; }
  };
  return el;
}

window.addEventListener('pagehide', () => {
  for (const [id, viewerId] of viewers) api.rtspAction(id, 'preview/stop', { viewerId }).catch(() => {});
});
try {
  document.querySelector('#wall').replaceChildren(...(await api.getRtsp()).map(tile));
} catch (e) { document.querySelector('#status').textContent = e.message; }
