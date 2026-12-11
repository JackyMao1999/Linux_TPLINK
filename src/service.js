export function createViewerId() {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('');
}

export function createCameraService() {
  async function request(path, method = 'GET', value, keepalive = false) {
    let response;
    try {
      response = await fetch(`/api${path}`, {
        method, cache: 'no-store', keepalive,
        ...(method === 'GET' ? {} : {
          headers: { 'Content-Type': 'application/json', 'X-Camera-Request': '1' },
          body: JSON.stringify(value || {}),
        }),
        signal: AbortSignal.timeout(path === '/sd/timeline' ? 90000 : 30000),
      });
    } catch (error) {
      if (error.name === 'TimeoutError') throw new Error('请求超时，请重新查询或稍后重试。');
      throw new Error('无法连接摄像机服务，请运行 ./start.sh 后重试。');
    }
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || '后台操作失败');
    return data;
  }
  return {
    async recordLive(value, signal) {
      const response = await fetch('/api/live/record', {
        method: 'POST', cache: 'no-store', signal,
        headers: { 'Content-Type': 'application/json', 'X-Camera-Request': '1' },
        body: JSON.stringify(value),
      });
      if (!response.ok) throw Error((await response.json()).error || '无法开始实时录制');
      return response.body.getReader();
    },
    stopLive: value => request('/live/stop', 'POST', value, true),
    stopDirect: viewer => request('/sd/direct/stop', 'POST', { viewer }, true),
    sdTimeline: value => request('/sd/timeline', 'POST', value),
    sdSegment: value => request('/sd/segment', 'POST', value),
    sdList: value => request('/sd/list', 'POST', value),
    sdPrepare: value => request('/sd/prepare', 'POST', value),
    sdJob: id => request('/sd/jobs/' + encodeURIComponent(id)),
    sdClip: value => request('/sd/clip', 'POST', value),
    getRtsp: () => request('/rtsp'),
    configureRtsp: (id, value) => request(`/rtsp/${id}`, 'PUT', value),
    rtspAction: (id, action, value) => request(`/rtsp/${id}/${action}`, 'POST', value, action === 'preview/stop'),
    getExports: () => request('/exports'),
  };
}
