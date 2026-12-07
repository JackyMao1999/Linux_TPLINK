// Keep only a short playback window in the browser's Media Source buffer.
const mime = 'video/mp4; codecs="avc1.42E01F, mp4a.40.2"';
export const supportsDirect = () => Boolean(window.MediaSource?.isTypeSupported(mime));

function nextEvent(target, name, signal, start) {
  return new Promise((resolve, reject) => {
    const listeners = new AbortController();
    const done = (fn, value) => { listeners.abort(); fn(value); };
    const options = { once: true, signal: listeners.signal };
    target.addEventListener(name, () => done(resolve), options);
    target.addEventListener('error', () => done(reject, Error('浏览器无法解码录像')), options);
    signal.addEventListener('abort', () => done(reject, signal.reason), options);
    try { signal.throwIfAborted(); start?.(); }
    catch (error) { done(reject, error); }
  });
}

export async function playDirect(video, request, signal) {
  const media = new MediaSource();
  const url = URL.createObjectURL(media);
  let reader;
  try {
    await nextEvent(media, 'sourceopen', signal, () => { video.src = url; });
    const buffer = media.addSourceBuffer(mime);
    const response = await fetch('/api/sd/direct', {
      method: 'POST', cache: 'no-store', signal,
      headers: { 'Content-Type': 'application/json', 'X-Camera-Request': '1' },
      body: JSON.stringify(request),
    });
    if (!response.ok) throw Error((await response.json()).error || '无法打开录像');
    reader = response.body.getReader();
    while (true) {
      const ranges = buffer.buffered;
      if (ranges.length && ranges.end(ranges.length - 1) - video.currentTime > 12) {
        await nextEvent(video, 'timeupdate', signal);
        continue;
      }
      if (ranges.length && video.currentTime - ranges.start(0) > 16) {
        await nextEvent(buffer, 'updateend', signal, () => buffer.remove(0, video.currentTime - 8));
      }
      const { value, done } = await reader.read();
      signal.throwIfAborted();
      if (done) break;
      await nextEvent(buffer, 'updateend', signal, () => buffer.appendBuffer(value));
    }
    media.endOfStream();
  } finally {
    URL.revokeObjectURL(url);
    if (reader) reader.releaseLock();
  }
}
