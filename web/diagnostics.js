import { byId, text, download } from './ui.js';
import { createRehearsal } from './rehearsal.js';

function counters() {
  return {
    frames: 0, skipped: 0, results: 0, late: 0, tracked: 0, multiple: 0,
    latency: 0, worst: 0, samples: 0, gaps: 0, lastAudio: 0, clipped: 0,
  };
}

export function createDiagnostics(mic, refresh) {
  const dialog = byId('diagnostics');
  const rows = new Map();
  let stats = counters();
  let active, lastTest;
  let camera = '꺼짐', microphone = '꺼짐', model = '대기', mode = '';
  let cameraReady = false, micReady = false;
  let latestMovement;
  let deadline;
  let testStart;
  let lastUpdate = -Infinity;

  function entry(name, value) {
    if (!rows.has(name)) {
      const title = document.createElement('dt');
      title.textContent = name;
      const description = document.createElement('dd');
      byId('health').append(title, description);
      rows.set(name, description);
    }
    const node = rows.get(name);
    if (node.textContent !== value) node.textContent = value;
  }

  function render(now = performance.now()) {
    if (!dialog.open) return;
    lastUpdate = now;
    entry('카메라', camera);
    entry('얼굴 추적', model);
    entry('입력 / 건너뜀', stats.frames + ' / ' + stats.skipped + ' 프레임');
    entry('유효 얼굴', stats.tracked + ' / ' + stats.results + '회 · 여러 얼굴 ' + stats.multiple + '회');
    entry('평균 / 최대 지연', stats.results ? Math.round(stats.latency / stats.results) + ' / ' + Math.round(stats.worst) + ' ms' : '—');
    entry('350ms 이상 지연', stats.late + '회');
    entry('추가 분석', mode || '꺼짐');
    const extra = latestMovement;
    if (extra || rows.has('추가 분석 결과')) {
      entry('추가 분석 결과', extra ? extra.backend + ' · ' + extra.count + '개 · ' +
        Math.round(extra.latency) + ' ms' + (extra.mode === 'motion' ? ' · 변화 ' + (100 * extra.ratio).toFixed(1) + '%' : '') : '—');
    }
    entry('마이크', microphone);
    entry('오디오 입력', stats.samples + '개 · 100ms 초과 간격 ' + stats.gaps + '회');
    entry('클리핑 표본', stats.clipped + '개');
    const wav = mic.stats;
    entry('녹음 버퍼', wav.sampleRate ? '대기 ' + wav.queued + ' · 누락 ' + wav.dropped + ' · ' +
      (mic.recording ? '기록 중' : wav.flushComplete ? '완료' : '일부 누락') : '녹음 전');
    if (active) text('test-note', '두 입력을 확인하고 있어요. 남은 시간 ' + Math.max(0, Math.ceil((testStart + 30000 - now) / 1000)) + '초');
  }

  function finish(reason) {
    if (!active) return;
    clearTimeout(deadline);
    const result = active.finish(performance.now());
    active = null;
    if (result) {
      const { duration, summary } = result;
      lastTest = { reason, duration, summary, ...stats, wav: { ...mic.stats }, mode };
      delete lastTest.lastAudio;
      text('test-note', reason + ' · ' + (duration / 1000).toFixed(1) + '초 · 영상 ' + stats.frames +
        '장 · 오디오 ' + stats.samples + '개 · 짝이 맞은 얼굴 표본 ' + summary.paired + '개 · ' +
        (summary.meanOffsetMs == null ? '시간차 측정 불가' : '평균 시각 차이 ' + summary.meanOffsetMs.toFixed(1) + ' ms'));
      byId('export-test').disabled = false;
    }
    text('test-start', '30초 동시 점검');
    refresh();
    render();
  }

  byId('diagnose').addEventListener('click', () => {
    dialog.showModal();
    render();
  });
  byId('test-start').addEventListener('click', () => {
    if (active) return finish('중간 종료');
    if (!cameraReady || !micReady || mic.recording) {
      text('test-note', mic.recording ? '녹음을 마친 뒤 점검해 주세요.' : '장치 설정에서 카메라와 마이크를 모두 켜 주세요.');
      return;
    }
    testStart = performance.now();
    stats = counters();
    active = createRehearsal();
    active.begin(testStart);
    text('test-start', '점검 마치기');
    byId('export-test').disabled = true;
    deadline = setTimeout(() => finish('점검 완료'), 30000);
    refresh();
    render();
  });
  byId('export-test').addEventListener('click', () => {
    if (lastTest) download(new Blob([JSON.stringify(lastTest, null, 2)], { type: 'application/json' }), 'motion-camera-diagnostics.json');
  });
  dialog.addEventListener('close', () => finish('점검 창 닫힘'));

  return {
    get running() { return !!active; },
    camera(description, state, ready) {
      camera = description;
      model = state;
      cameraReady = ready;
      if (!ready) finish('카메라 중단');
      if (ready) stats = counters();
      render();
    },
    microphone(description, ready) {
      microphone = description;
      micReady = ready;
      if (!ready) finish('마이크 중단');
      stats.lastAudio = 0;
      render();
    },
    mode(message) {
      mode = message;
      latestMovement = null;
    },
    movement(sample) {
      latestMovement = sample;
      if (sample.mode === 'motion') active?.movement(sample);
    },
    frame(now, skip) {
      stats.frames++;
      if (skip) stats.skipped++;
      if (dialog.open && now - lastUpdate > 300) render(now);
    },
    result(data, now) {
      const delay = now - data.time;
      stats.results++;
      stats.latency += delay;
      stats.worst = Math.max(stats.worst, delay);
      if (delay >= 350) stats.late++;
      if (data.count > 1) stats.multiple++;
    },
    face(sample) {
      stats.tracked++;
      active?.face(sample);
    },
    missing(time) { active?.missing(time); },
    audio(sample) {
      stats.samples++;
      if (sample.clipping > 0) stats.clipped++;
      if (stats.lastAudio && sample.time - stats.lastAudio > 100) stats.gaps++;
      stats.lastAudio = sample.time;
      active?.audio(sample);
      if (dialog.open && sample.time - lastUpdate > 300) render(sample.time);
    },
  };
}
