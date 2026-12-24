import { createTrackingState } from './tracking-state.js';

const startupLimit = 15000;
const desktop = window.chrome?.webview;

async function configureCamera(track) {
  if (desktop) desktop.postMessage('camera-start:' + track.label);
  const capabilities = track.getCapabilities?.() || {};
  const advanced = [];
  // The Windows host already selects automatic exposure with fixed frame rate.
  for (const name of desktop ? ['focusMode'] : ['exposureMode', 'focusMode', 'whiteBalanceMode']) {
    if (capabilities[name]?.includes('continuous')) advanced.push({ [name]: 'continuous' });
  }
  if (advanced.length) {
    try {
      await track.applyConstraints({ ...track.getConstraints(), advanced });
    } catch {
      // Keep the negotiated stream when a driver refuses optional modes.
    }
  }
}

function release(stream) {
  for (const track of stream.getTracks()) track.stop();
}

export function openCamera(video, events, { deviceId, economy } = {}) {
  const frameRate = economy ? 15 : 30;
  const sampleInterval = 1000 / frameRate - 2;
  const inferenceWidth = economy ? 480 : 640;
  let closed = false;
  let worker;
  let stream;
  let track;
  let startupTimer;
  let tracking;
  let watchdog;
  let nextCheck;
  let frameRequest;
  let busy = false;
  let buffer;
  let lastSample = -Infinity;
  let dark = false;
  let changeSince = null;
  let lastReport = 0;
  let frameCount = 0;

  function stop() {
    closed = true;
    clearTimeout(startupTimer);
    clearTimeout(watchdog);
    if (frameRequest != null) video.cancelVideoFrameCallback(frameRequest);
    worker?.terminate();
    buffer = undefined;
    if (stream) {
      track.onended = track.onmute = null;
      desktop?.postMessage('camera-stop');
      release(stream);
    }
    video.srcObject = null;
  }

  function fail(code) {
    if (!closed) events.error(code);
  }

  function checkStream() {
    if (closed) return;
    const now = performance.now();
    const delay = tracking.check(now);
    nextCheck = now + delay;
    watchdog = setTimeout(checkStream, delay);
  }

  function measure({ luma, enhanced }, now) {
    // Separate entry and exit thresholds so auto-exposure can settle.
    const changing = dark ? luma > 105 : luma < 45;
    if (!changing) changeSince = null;
    else {
      changeSince ??= now;
      if (now - changeSince >= (dark ? 3000 : 600)) {
        dark = !dark;
        changeSince = null;
        // Keep driver timing stable when the camera moves past light sources.
        // Software correction and the optional screen light handle dark frames.
        events.light(dark);
      }
    }
    frameCount++;
    const elapsed = now - lastReport;
    if (elapsed >= 1000) {
      events.stats(Math.round(frameCount * 1000 / elapsed), enhanced);
      frameCount = 0;
      lastReport = now;
    }
  }

  function receive({ data }) {
    if (closed) return;
    if (data.type === 'error') {
      console.error('Motion recognition failed', data.message);
      fail('ModelError');
      return;
    }
    if (data.type !== 'result') return;
    busy = false;
    // Consumers copy their history and pose before the next capture.
    buffer = data.face?.buffer;
    const now = performance.now();
    events.result(data, now);
    if (track.muted) return tracking.pause();
    measure(data, now);
    const expiry = tracking.result(data, now);
    if (expiry != null && expiry < nextCheck) {
      clearTimeout(watchdog);
      checkStream();
    }
  }

  async function capture(now) {
    if (closed) return;
    frameRequest = video.requestVideoFrameCallback(capture);
    if (track.muted || !video.videoWidth || !video.videoHeight) return;
    tracking.frame(now);
    const skip = busy || now - lastSample < sampleInterval;
    events.frame(now, skip);
    if (skip) return;
    lastSample = now;
    busy = true;
    let bitmap;
    try {
      const scale = Math.min(1, inferenceWidth / Math.max(video.videoWidth, video.videoHeight));
      bitmap = await createImageBitmap(video, {
        resizeWidth: Math.round(video.videoWidth * scale),
        resizeHeight: Math.round(video.videoHeight * scale),
        resizeQuality: 'low',
      });
      if (closed) {
        bitmap.close();
        return;
      }
      worker.postMessage({ type: 'frame', bitmap, time: now, buffer }, buffer ? [bitmap, buffer] : [bitmap]);
      buffer = undefined;
    } catch {
      bitmap?.close();
      fail('NotReadableError');
    }
  }

  function loadModels() {
    worker = new Worker('./vision-worker.js', { type: 'module' });
    worker.onerror = () => fail('ModelError');
    return new Promise((resolve) => {
      worker.onmessage = (event) => {
        if (event.data.type === 'ready') resolve();
        else receive(event);
      };
    });
  }

  async function start() {
    if (closed) return;
    try {
      const granted = await navigator.mediaDevices.getUserMedia({
        video: {
          width: { ideal: economy ? 640 : 1280 },
          height: { ideal: economy ? 480 : 720 },
          frameRate: { ideal: frameRate },
          ...(deviceId ? { deviceId: { exact: deviceId } } : { facingMode: 'user' }),
        },
        audio: false,
      });
      if (closed) {
        release(granted);
        return;
      }
      stream = granted;
      track = stream.getVideoTracks()[0];
      track.onended = () => fail('NotFoundError');
      video.srcObject = stream;
      events.loading(track);
      startupTimer = setTimeout(() => fail('ModelError'), startupLimit);
      await Promise.all([video.play(), loadModels(), configureCamera(track)]);
      if (closed) return;
      clearTimeout(startupTimer);
      worker.onmessage = receive;
      lastReport = performance.now();
      tracking = createTrackingState(events, lastReport);
      events.ready();
      track.onmute = () => tracking.pause();
      checkStream();
      frameRequest = video.requestVideoFrameCallback(capture);
    } catch (error) {
      fail(stream ? 'ModelError' : error.name);
    }
  }

  queueMicrotask(start);
  return { stop };
}
