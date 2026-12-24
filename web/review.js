import { exportSession, importSession } from './rehearsal.js';
import { byId, text, download } from './ui.js';

const lanes = [
  { color: '--mint', field: 'jaw', scale: value => value },
  { color: '--gold', field: 'yaw', scale: value => Math.abs(value) / 90 },
  { color: '--sky', field: 'db', scale: value => (value + 60) / 60 },
];

function createChart(canvas) {
  const ctx = canvas.getContext('2d');
  let samples = [];
  let colors;
  let width = 0;
  let height = 0;

  let cursor;
  function draw(points, selected) {
    cursor = selected;
    samples = points;
    if (!width || !height) return;
    const laneHeight = height / lanes.length;
    ctx.clearRect(0, 0, width, height);
    ctx.lineWidth = 1;
    ctx.strokeStyle = colors.grid;
    ctx.setLineDash([3, 4]);
    ctx.beginPath();
    for (let i = 1; i < 5; i++) {
      const x = Math.round(width * i / 5) + .5;
      ctx.moveTo(x, 0);
      ctx.lineTo(x, height);
    }
    for (let i = 1; i <= lanes.length; i++) {
      const y = laneHeight * i - 5;
      ctx.moveTo(0, y);
      ctx.lineTo(width, y);
    }
    ctx.stroke();
    ctx.setLineDash([]);
    if (!points.length) return;
    ctx.lineWidth = 1.8;
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';
    const spacing = (width - 4) / Math.max(1, points.length - 1);
    if (selected != null) {
      ctx.fillStyle = colors.cursor;
      ctx.fillRect(2 + selected * spacing, 0, 1, height);
    }
    for (let i = 0; i < lanes.length; i++) {
      const lane = lanes[i];
      ctx.strokeStyle = colors[i];
      ctx.beginPath();
      let connected = false;
      for (let j = 0; j < points.length; j++) {
        const value = points[j][lane.field];
        if (value == null) {
          connected = false;
          continue;
        }
        const strength = Math.max(0, Math.min(1, lane.scale(value)));
        const x = 2 + j * spacing;
        const y = (i + 1) * laneHeight - 5 - strength * (laneHeight - 10);
        // A tiny segment renders isolated observations without spanning a gap.
        if (!connected) ctx.moveTo(x - .5, y);
        ctx.lineTo(x, y);
        connected = true;
      }
      ctx.stroke();
    }
  }

  new ResizeObserver(([entry]) => {
    width = entry.contentRect.width;
    height = entry.contentRect.height;
    if (!width || !height) return;
    const ratio = Math.min(devicePixelRatio, 2);
    canvas.width = Math.round(width * ratio);
    canvas.height = Math.round(height * ratio);
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    const style = getComputedStyle(canvas);
    colors = lanes.map(lane => style.getPropertyValue(lane.color));
    colors.grid = style.getPropertyValue('--stroke');
    colors.cursor = style.getPropertyValue('--subtle');
    draw(samples, cursor);
  }).observe(canvas);
  return draw;
}

function seconds(time) {
  return (time / 1000).toFixed(1) + '초';
}

function values({ duration, summary, legacy }) {
  const tracked = Math.round(100 * summary.trackedMs / duration);
  const audio = summary.audioMs > 0;
  return [
    ['연습 시간', seconds(duration)],
    ['얼굴 추적', legacy ? '—' : tracked + '%'],
    ['고개 돌림', summary.trackedMs ? seconds(summary.turnedMs) : '—'],
    ['화면 가장자리', summary.trackedMs ? seconds(summary.offCenterMs) : '—'],
    ['추적 복구', summary.trackedMs ? summary.recoveries + '회' : '—'],
    ['최대 움직임 면적', summary.peakMotion == null ? '—' : (summary.peakMotion * 100).toFixed(1) + '%'],
    ['마이크 입력', audio ? seconds(summary.audioMs) : '—'],
    ['말소리 후보', audio ? seconds(summary.speechMs) : '—'],
    ['조용한 구간', audio ? seconds(summary.quietMs) : '—'],
    ['소리 잘림', audio ? summary.clips + '회' : '—'],
    ['최대 음량', audio ? summary.peakDb.toFixed(1) + ' dBFS' : '—'],
  ];
}

function renderSummary(result, previous) {
  const table = byId('results');
  table.replaceChildren();
  const before = previous && values(previous);
  for (const [i, [title, value]] of values(result).entries()) {
    const row = table.insertRow();
    const heading = document.createElement('th');
    heading.scope = 'row';
    heading.textContent = title;
    row.append(heading);
    row.insertCell().textContent = value;
    row.insertCell().textContent = before ? before[i][1] : '—';
  }
  const s = result.summary;
  const offset = s.meanOffsetMs == null ? '—' : s.meanOffsetMs.toFixed(1) + 'ms';
  text('advice', s.advice);
  text('duration', seconds(result.duration));
  text('sync', '입력 시각 차이 평균 ' + offset + ' · 80ms 이내 연결 ' + s.paired +
    '건 · 연결되지 않은 얼굴 표본 ' + s.unpaired + '건 · 음량 표본 재사용 ' + s.reused +
    '건 · 저장 한도 초과 ' + s.dropped + '건. 마이크 표본 ' + s.audioSamples +
    '개 중 말소리 후보 ' + s.speechCandidates + '개. 조용한 구간은 −45 dBFS 미만이에요.' +
    (s.recoveries ? ' 가장 긴 추적 복구 시간 ' + seconds(s.longestReacquisitionMs) : ''));
}

export function createReview(onRetry, onResultChange) {
  const dialog = byId('review');
  const diagnostics = byId('diagnostics');
  const fileInput = byId('import-log');
  const liveChart = createChart(byId('live-chart'));
  const resultChart = createChart(byId('result-chart'));
  const inspect = byId('inspect');
  let last;
  let previous;
  let importing;

  function drawLive(samples = []) {
    liveChart(samples);
    const point = samples.at(-1);
    const mouth = point?.jaw == null ? '—' : Math.round(point.jaw * 100) + '%';
    const turn = point?.yaw == null ? '—' : Math.round(Math.abs(point.yaw)) + '°';
    const db = point?.db == null ? '—' : Math.round(point.db) + ' dBFS';
    text('trend-values', [mouth, turn, db].join(' · '));
  }

  function inspectTime() {
    if (!last) return;
    const index = inspect.valueAsNumber;
    const point = last.samples[index];
    const readings = [seconds(point.time - last.start)];
    if (point.jaw != null) readings.push('입 ' + Math.round(point.jaw * 100) + '%');
    if (point.yaw != null) readings.push('회전 ' + Math.round(Math.abs(point.yaw)) + '°');
    if (point.movement != null) readings.push('움직임 ' + (point.movement * 100).toFixed(1) + '%');
    if (point.db != null) {
      readings.push(Math.round(point.db) + ' dBFS');
      if (point.clipping) readings.push('소리 잘림');
      else if (point.speech) readings.push('말소리 후보');
      else if (point.db < -45) readings.push('조용한 구간');
    }
    if (readings.length === 1) readings.push('측정값 없음');
    const caption = readings.join(' · ');
    inspect.setAttribute('aria-valuetext', caption);
    text('at-time', caption);
    resultChart(last.samples, index);
  }
  inspect.addEventListener('input', inspectTime);

  function open() {
    if (!last || dialog.open || document.hidden) return;
    dialog.showModal();
    dialog.scrollTop = 0;
  }

  function show(result) {
    if (!result) return;
    importing?.abort();
    if (last && last.id !== result.id) {
      previous = { summary: last.summary, duration: last.duration, legacy: last.legacy };
    }
    last = result;
    renderSummary(result, previous);
    inspect.max = result.samples.length - 1;
    inspect.value = Math.min(result.samples.length - 1, Math.floor((result.summary.peakMotionMs ?? 0) / 100));
    inspectTime();
    onResultChange();
    open();
  }

  function reset() {
    importing?.abort();
    last = previous = undefined;
    dialog.close();
    byId('results').replaceChildren();
    for (const id of ['sync', 'advice', 'duration', 'at-time']) text(id, '');
    inspect.removeAttribute('aria-valuetext');
    resultChart([]);
    onResultChange();
  }

  byId('retry').addEventListener('click', () => {
    dialog.close();
    onRetry();
  });
  byId('clear-results').addEventListener('click', reset);
  byId('export-summary').addEventListener('click', () => {
    const { id, duration, summary, legacy = false } = last;
    const data = JSON.stringify({ schema: 'motion-camera-summary-v1', id, durationMs: duration, legacy, summary }, null, 2);
    download(new Blob([data], { type: 'application/json' }), 'motion-summary-' + id + '.json');
  });
  byId('export-log').addEventListener('click', () => {
    download(exportSession(last), 'motion-rehearsal-' + last.id + '.jsonl');
  });

  diagnostics.addEventListener('close', () => {
    importing?.abort();
    text('import-note', '시계열 JSONL 파일을 선택하세요. 이전 버전은 첫 마이크 세션에서 최대 30초를 읽어요.');
  });
  fileInput.addEventListener('change', async () => {
    const file = fileInput.files[0];
    if (!file) return;
    fileInput.value = '';
    importing?.abort();
    const request = new AbortController();
    importing = request;
    text('import-note', '기록을 확인하고 있어요.');
    const deadline = setTimeout(() => {
      request.abort();
      text('import-note', '기록 읽기가 지연돼요. 파일을 확인하고 다시 선택하세요.');
    }, 15000);
    request.signal.addEventListener('abort', () => clearTimeout(deadline), { once: true });
    try {
      const result = await importSession(file, request.signal);
      if (request.signal.aborted || !diagnostics.open) return;
      diagnostics.close();
      show(result);
    } catch (error) {
      if (!request.signal.aborted) text('import-note', error.message);
    } finally {
      clearTimeout(deadline);
      if (importing === request) importing = null;
    }
  });

  drawLive();
  return { show, open, reset, drawLive, get last() { return last; } };
}
