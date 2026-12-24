import { createTracker } from './movement-tracker.js';

const modes = {
  pose: { title: '자세', model: 'MediaPipe Pose Landmarker (.task)', extension: '.task' },
  object: { title: '물체', model: 'MediaPipe Object Detector (.tflite)', extension: '.tflite' },
};
const links = [
  [11, 12], [11, 13], [13, 15], [15, 19], [12, 14], [14, 16], [16, 20],
  [11, 23], [12, 24], [23, 24], [23, 25], [25, 27], [27, 31],
  [24, 26], [26, 28], [28, 32],
];
const expiry = 350;

function visible(point) {
  return point && point.visibility >= .55 && point.x >= 0 && point.x <= 1 && point.y >= 0 && point.y <= 1;
}

function drawJoints(ctx, width, height, joints, unit) {
  ctx.beginPath();
  for (const [from, to] of links) {
    const a = joints[from], b = joints[to];
    if (!visible(a) || !visible(b)) continue;
    ctx.moveTo((1 - a.x) * width, a.y * height);
    ctx.lineTo((1 - b.x) * width, b.y * height);
  }
  ctx.stroke();
  ctx.beginPath();
  for (let i = 11; i < joints.length; i++) {
    const point = joints[i];
    if (!visible(point)) continue;
    const x = (1 - point.x) * width, y = point.y * height;
    ctx.moveTo(x + 4 * unit, y);
    ctx.arc(x, y, 4 * unit, 0, Math.PI * 2);
  }
  ctx.fill();
}

function drawRegion(ctx, width, height, region, unit, ink, background) {
  const x = region.left * width, y = region.top * height;
  const w = (region.right - region.left) * width;
  const h = (region.bottom - region.top) * height;
  ctx.strokeRect(x, y, w, h);
  let label = region.label;
  if (!label) {
    label = '#' + region.id;
    if (region.bodyCandidate) label += ' 세로 영역';
    if (region.clipped) label += ' 가장자리';
    const cx = region.x * width, cy = region.y * height;
    ctx.beginPath();
    ctx.arc(cx, cy, 4 * unit, 0, 2 * Math.PI);
    ctx.fillStyle = ink;
    ctx.fill();
    const dx = region.dx * width, dy = region.dy * height;
    const distance = Math.hypot(dx, dy);
    if (distance > 8 * unit) {
      const vx = dx / distance * unit;
      const vy = dy / distance * unit;
      ctx.beginPath();
      ctx.moveTo(cx - dx, cy - dy);
      ctx.lineTo(cx, cy);
      ctx.lineTo(cx - 9 * vx + 5 * vy, cy - 9 * vy - 5 * vx);
      ctx.moveTo(cx, cy);
      ctx.lineTo(cx - 9 * vx - 5 * vy, cy - 9 * vy + 5 * vx);
      ctx.stroke();
    }
  }
  const tagWidth = Math.min(width, ctx.measureText(label).width + 12 * unit);
  const tagHeight = 22 * unit;
  const left = Math.max(0, Math.min(x, width - tagWidth));
  const top = Math.max(0, Math.min(y >= tagHeight ? y - tagHeight : y, height - tagHeight));
  ctx.fillStyle = background;
  ctx.fillRect(left, top, tagWidth, tagHeight);
  ctx.fillStyle = ink;
  ctx.fillText(label, left + 6 * unit, top + tagHeight / 2, tagWidth - 12 * unit);
}

export function createMovement(video, canvas, onStatus, onSample) {
  const ctx = canvas.getContext('2d', { alpha: false });
  const files = {};
  let mode = 'off';
  let accelerate = false;
  let sensitivity = 50;
  let worker, timeout, backend, ready, busy;
  let thumbnail, track, result;
  let lastSample, lastDraw, ink, background;
  canvas.hidden = true;

  function drawSnapshot(context, width, height) {
    if (canvas.hidden || !video.videoWidth || video.readyState < 2) return false;
    context.save();
    context.translate(width, 0);
    context.scale(-1, 1);
    context.drawImage(video, 0, 0, width, height);
    context.restore();
    if (!result || performance.now() - result.time > expiry) return true;
    const unit = Math.max(.8, width / 650);
    context.save();
    context.lineWidth = 2 * unit;
    context.strokeStyle = context.fillStyle = ink;
    context.shadowColor = background;
    context.shadowBlur = 3 * unit;
    if (result.joints) {
      drawJoints(context, width, height, result.joints, unit);
    } else {
      context.font = '600 ' + Math.round(13 * unit) + 'px "Malgun Gothic", sans-serif';
      context.textBaseline = 'middle';
      for (const region of result.regions || result.objects) {
        drawRegion(context, width, height, region, unit, ink, background);
      }
    }
    context.restore();
    return true;
  }

  function releaseWorker() {
    clearTimeout(timeout);
    worker?.terminate();
    worker = null;
    ready = busy = false;
    result = null;
  }

  function stop() {
    releaseWorker();
    thumbnail = track = null;
    lastSample = lastDraw = -Infinity;
    canvas.hidden = true;
    canvas.width = canvas.height = 0;
    onStatus(mode === 'off' ? '' : '카메라 영상 대기 중');
  }

  function fail() {
    releaseWorker();
    if (backend === 'GPU') {
      launch('CPU');
    } else {
      onStatus(modes[mode].title + ' 모델을 실행할 수 없어요. 호환되는 파일을 다시 선택하세요.');
    }
  }

  function launch(delegate) {
    backend = delegate;
    let late = 0;
    onStatus(modes[mode].title + ' 모델 준비 중 · ' + backend);
    try {
      const task = new Worker('./movement-worker.js', { type: 'module' });
      worker = task;
      task.onerror = () => { if (task === worker) fail(); };
      task.onmessage = ({ data }) => {
        if (task !== worker) return;
        clearTimeout(timeout);
        if (data.type === 'missing') {
          releaseWorker();
          onStatus('모델 파일을 선택하거나 npm run models로 설치해 주세요.');
          return;
        }
        if (data.type === 'error') return fail();
        if (data.type === 'ready') {
          ready = true;
          onStatus(modes[mode].title + ' 분석 중 · ' + backend);
          return;
        }
        busy = false;
        const latency = performance.now() - data.time;
        result = latency < expiry ? data : null;
        // Some WebGL implementations run in software. Switch once if even
        // after warmup they keep returning expired measurements.
        if (!result) {
          late++;
          if (late === 3) {
            if (backend === 'GPU') return fail();
            onStatus(modes[mode].title + ' 분석 지연 · 오래된 결과는 숨겨요.');
          }
        } else {
          if (late >= 3) onStatus(modes[mode].title + ' 분석 중 · ' + backend);
          late = 0;
        }
        const count = data.objects?.length ?? Number(data.joints.some(visible));
        onSample({ mode, time: data.time, backend, latency, count: result ? count : 0, ratio: 0 });
      };
      task.postMessage({ mode, file: files[mode], backend });
      timeout = setTimeout(fail, 15000);
    } catch {
      fail();
    }
  }

  function begin() {
    const scale = Math.min(1, 960 / Math.max(video.videoWidth, video.videoHeight));
    canvas.width = Math.round(video.videoWidth * scale);
    canvas.height = Math.round(video.videoHeight * scale);
    canvas.hidden = false;
    const style = getComputedStyle(canvas);
    ink = style.getPropertyValue('--mint').trim();
    background = style.getPropertyValue('--backdrop').trim();
    if (mode === 'motion') {
      const ratio = 128 / Math.max(canvas.width, canvas.height);
      const width = Math.round(canvas.width * ratio), height = Math.round(canvas.height * ratio);
      thumbnail = new OffscreenCanvas(width, height).getContext('2d', { willReadFrequently: true });
      thumbnail.translate(width, 0);
      thumbnail.scale(-1, 1);
      track = createTracker(width, height);
      onStatus('움직인 영역과 이동 방향을 표시해요. 관절은 전신 자세 모드에서 확인하세요.');
    } else if (modes[mode]) {
      launch(accelerate ? 'GPU' : 'CPU');
    } else {
      onStatus('거울 모드 · 카메라 화면');
    }
  }

  async function infer(task, time) {
    busy = true;
    let bitmap;
    try {
      const scale = Math.min(1, 512 / Math.max(canvas.width, canvas.height));
      bitmap = await createImageBitmap(video, {
        resizeWidth: Math.round(canvas.width * scale),
        resizeHeight: Math.round(canvas.height * scale),
        resizeQuality: 'low',
      });
      if (task !== worker) return bitmap.close();
      task.postMessage({ bitmap, time }, [bitmap]);
      timeout = setTimeout(fail, 5000);
    } catch {
      bitmap?.close();
      if (task === worker) fail();
    }
  }

  function frame(now) {
    if (mode === 'off' || !video.videoWidth || video.readyState < 2) return;
    if (canvas.hidden) begin();
    if (track && now - lastSample >= 90) {
      lastSample = now;
      const { width, height } = thumbnail.canvas;
      thumbnail.drawImage(video, 0, 0, width, height);
      result = track(thumbnail.getImageData(0, 0, width, height).data, now, sensitivity);
      onSample({
        time: now, mode, backend: 'CPU', ratio: result.ratio,
        count: result.regions.length, latency: performance.now() - now,
      });
    } else if (ready && !busy && now - lastSample >= 125) {
      lastSample = now;
      infer(worker, now);
    }
    if (now - lastDraw >= 31) {
      lastDraw = now;
      drawSnapshot(ctx, canvas.width, canvas.height);
    }
  }

  function setMode(next) {
    mode = next;
    stop();
  }

  function setModel(kind, file) {
    if (!modes[kind] || !file) return;
    if (!file.name.toLowerCase().endsWith(modes[kind].extension) || !file.size || file.size > 64 * 1024 * 1024) {
      onStatus(modes[kind].model + ' 형식으로 64 MB 이하 파일을 선택하세요.');
      return;
    }
    files[kind] = file;
    if (mode === kind) setMode(kind);
  }

  function setSensitivity(value) {
    sensitivity = Math.min(100, Math.max(1, Number(value)));
  }

  function setAcceleration(enabled) {
    accelerate = enabled;
    if (modes[mode]) stop();
  }

  return { frame, stop, drawSnapshot, setMode, setModel, setSensitivity, setAcceleration };
}
