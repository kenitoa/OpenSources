import { byId, text, download } from './ui.js';
import { createMicrophone } from './audio.js';
import { createRecording } from './recording.js';
import { createDevices } from './devices.js';
import { createDiagnostics } from './diagnostics.js';
import { createMovement } from './movement.js';
import { createRehearsal } from './rehearsal.js';
import { createReview } from './review.js';

const duration = 30000;
const defaultHint = '카메라를 켜고 한 문장을 읽어 보세요. 마이크를 켜면 목소리도 함께 확인할 수 있어요.';

function setupPreview(video, diagnostics, run) {
  const mode = byId('mode');
  const picker = byId('model-file');
  const overlay = createMovement(video, byId('movement'), message => {
    diagnostics.mode(message);
    text('mode-status', message);
    text('overlay-status', message);
  }, sample => {
    diagnostics.movement(sample);
    if (sample.mode === 'motion') run.movement(sample);
  });
  byId('view-settings').addEventListener('click', () => byId('display-settings').showModal());
  function selectMode() {
    const value = mode.value;
    const experimental = value === 'pose' || value === 'object';
    byId('sensitivity-label').hidden = value !== 'motion';
    byId('model-picker').hidden = !experimental;
    picker.value = '';
    if (experimental) {
      picker.accept = value === 'pose' ? '.task' : '.tflite';
      text('model-type', value === 'pose' ? '자세 모델 선택 (.task)' : '사물 모델 선택 (.tflite)');
    }
    overlay.setMode(value);
    text('view-settings', ['화면 모드', '카메라', '움직임', '전신 자세', '사물 감지'][mode.selectedIndex]);
  }
  mode.addEventListener('change', selectMode);
  byId('accelerate').addEventListener('change', event => overlay.setAcceleration(event.target.checked));
  byId('sensitivity').addEventListener('input', ({ target }) => {
    overlay.setSensitivity(target.value);
    text('sensitivity-value', target.value);
  });
  picker.addEventListener('change', () => overlay.setModel(mode.value, picker.files[0]));
  byId('tools').addEventListener('click', event => {
    if (event.target.getAttribute('aria-controls') === 'avatar' && mode.value !== 'off') {
      mode.value = 'off';
      selectMode();
    }
  });

  const dialog = byId('capture-options');
  byId('snapshot').addEventListener('click', () => {
    text('capture-note', '');
    dialog.showModal();
  });
  function snapshot(includeAnalysis) {
    if (video.readyState < 2 || !video.videoWidth) {
      text('capture-note', '카메라 화면이 준비되면 다시 시도하세요.');
      return;
    }
    const image = document.createElement('canvas');
    const width = image.width = video.videoWidth;
    const height = image.height = video.videoHeight;
    const ctx = image.getContext('2d');
    if (!includeAnalysis || !overlay.drawSnapshot(ctx, width, height)) {
      ctx.save();
      ctx.translate(width, 0);
      ctx.scale(-1, 1);
      ctx.drawImage(video, 0, 0);
      ctx.restore();
    }
    if (includeAnalysis) {
      if (mode.value === 'off') {
        const contour = byId('contour');
        const ratio = Math.min(width * .32 / contour.width, height * .6 / contour.height);
        const w = contour.width * ratio, h = contour.height * ratio;
        ctx.fillStyle = '#0c131fdd';
        ctx.fillRect(width - w, height - h, w, h);
        ctx.drawImage(contour, width - w, height - h, w, h);
      }
      const size = Math.max(14, Math.round(height * .033));
      ctx.font = '600 ' + size + 'px sans-serif';
      const caption = [byId('status').textContent, byId('expression').textContent].filter(Boolean).join(' · ');
      ctx.fillStyle = '#0c131fdd';
      ctx.fillRect(0, 0, ctx.measureText(caption).width + 2 * size, 2.4 * size);
      ctx.fillStyle = '#f3f7fb';
      ctx.fillText(caption, size, 1.55 * size);
    }
    image.toBlob(blob => {
      image.width = image.height = 0;
      if (!blob) return text('capture-note', '이미지를 만들 수 없어요. 다시 시도해 주세요.');
      download(blob, 'motion-camera-' + (includeAnalysis ? 'analysis-' : '') + Date.now() + '.png');
      dialog.close();
    });
  }
  byId('save-camera').addEventListener('click', () => snapshot(false));
  byId('save-overlay').addEventListener('click', () => snapshot(true));
  return overlay;
}

export function createStudio(video, switchCamera, setRehearsing) {
  const run = createRehearsal();
  const review = createReview(retry, refresh);
  const mic = createMicrophone({
    onSample(sample) {
      devices.onSample(sample);
      if (devices.searching) return;
      run.audio(sample);
      diagnostics.audio(sample);
      draw(performance.now());
    },
    onState(state, detail) { devices.onState(state, detail); },
    onRecording(blob, stats) {
      recording.recorded(blob, stats);
      refresh();
    },
  });
  const recording = createRecording(mic, refresh);
  const diagnostics = createDiagnostics(mic, refresh);
  const overlay = setupPreview(video, diagnostics, run);
  const devices = createDevices(mic, {
    switchCamera,
    refresh,
    locked: () => running || diagnostics.running,
    state(state, detail) {
      diagnostics.microphone(detail, state === 'live');
      if (state === 'error' && !devices.searching) text('practice-hint', detail);
      else if (state === 'live' && !running) setHint();
      if (!ready && !running && state === 'off') clearPreview();
      refresh();
    },
  });

  const practice = byId('practice');
  let ready = false, running = false;
  let cameraName = '';
  let lastChart = -Infinity;
  let startTime, timer;
  let headSince, edgeSince;
  let previousRecording = false;
  const frame = {};

  function setHint() {
    if (!ready) text('practice-hint', defaultHint);
    else if (running) text('practice-hint', '평소 속도로 발표해 보세요. 연습을 마치면 결과를 확인할 수 있어요.');
    else text('practice-hint', '연습 시작을 누르고 한 문장을 읽어 보세요. 화면에서 입과 고개의 움직임을 확인해요.');
  }

  function refresh() {
    previousRecording = mic.recording;
    recording.update(devices.live, devices.searching || diagnostics.running);
    devices.refresh();
    byId('import-log').disabled = running || diagnostics.running;
    byId('rehearse').disabled = !ready || devices.searching || diagnostics.running;
    byId('retry').disabled = !ready || devices.searching;
    text('retry', review.last?.summary.audioMs && !devices.live ? '마이크 켜고 재도전' : '다시 연습');
    byId('snapshot').disabled = !ready;
    byId('last-result').disabled = !review.last || running;
    byId('test-start').disabled = running || devices.searching;
    text('rehearse', running ? '연습 마치기' : '연습 시작');
  }

  function draw(now) {
    if (now - lastChart < 95) return;
    lastChart = now;
    if (previousRecording !== mic.recording) refresh();
    else if (mic.recording) recording.update(devices.live);
    if (!practice.hidden && !document.querySelector('dialog[open]')) review.drawLive(run.timeline(now));
  }

  function clearPreview() {
    run.reset();
    review.drawLive();
    headSince = edgeSince = null;
  }

  function tick() {
    const elapsed = performance.now() - startTime;
    if (elapsed >= duration) return finish();
    text('time-left', '0:' + String(Math.ceil((duration - elapsed) / 1000)).padStart(2, '0'));
    byId('practice-progress').value = elapsed;
    timer = setTimeout(tick, Math.min(100, duration - elapsed));
  }

  function begin() {
    if (running || !ready || devices.searching || diagnostics.running) return;
    byId('tools').querySelector('[aria-controls="practice"]').click();
    startTime = performance.now();
    run.begin(startTime);
    running = true;
    setRehearsing(true);
    refresh();
    setHint();
    tick();
  }

  async function retry() {
    if (review.last?.summary.audioMs && !devices.live) {
      if (!await mic.start(byId('mic-device').value)) return;
    }
    begin();
  }

  function finish() {
    if (!running) return;
    clearTimeout(timer);
    running = false;
    setRehearsing(false);
    const result = run.finish(performance.now());
    byId('practice-progress').value = 0;
    text('time-left', '0:30');
    setHint();
    mic.stop();
    review.show(result);
    refresh();
  }

  byId('last-result').addEventListener('click', review.open);
  byId('rehearse').addEventListener('click', () => running ? finish() : begin());
  for (const button of document.querySelectorAll('[data-close]')) {
    button.addEventListener('click', () => button.closest('dialog').close());
  }
  refresh();

  return {
    get running() { return running; },
    get options() { return devices.options; },
    loading(track) {
      const settings = track.getSettings();
      cameraName = (track.label || '카메라') + ' · ' + settings.width + '×' + settings.height +
        (settings.frameRate ? ' · ' + Math.round(settings.frameRate) + ' fps' : '');
      devices.setCamera(true, cameraName);
      diagnostics.camera(cameraName, '모델 준비 중', false);
    },
    ready() {
      ready = true;
      diagnostics.camera(cameraName, 'Face Landmarker · CPU', true);
      setHint();
      refresh();
    },
    frame(now, skipped) {
      diagnostics.frame(now, skipped);
      overlay.frame(now);
      draw(now);
    },
    result: diagnostics.result,
    face(data, pose) {
      frame.time = data.time;
      frame.jaw = data.scores[25];
      frame.yaw = pose?.rotation[1];
      frame.center = (data.face[234 * 2] + data.face[454 * 2]) / 2;
      run.face(frame);
      diagnostics.face(frame);
      headSince = Math.abs(frame.yaw) > 25 ? headSince ?? data.time : null;
      edgeSince = Math.abs(frame.center - .5) > .28 ? edgeSince ?? data.time : null;
      if (edgeSince != null && data.time - edgeSince > 700) return '얼굴을 화면 가운데로 옮겨 보세요.';
      if (headSince != null && data.time - headSince > 1000) return '카메라 쪽으로 고개를 돌려 보세요.';
    },
    missing() {
      headSince = edgeSince = null;
      const time = performance.now();
      run.missing(time);
      diagnostics.missing(time);
    },
    stop(reason) {
      ready = false;
      finish();
      if (!reason || reason === 'hidden') {
        devices.cancelSearch();
        mic.stop();
        recording.pause();
      }
      overlay.stop();
      text('overlay-status', '');
      text('mode-status', '카메라를 켜면 선택한 모드를 볼 수 있어요.');
      diagnostics.mode('');
      diagnostics.camera(reason?.endsWith('Error') ? '실패 · ' + reason : '꺼짐', '대기', false);
      devices.setCamera(false);
      clearPreview();
      setHint();
      refresh();
    },
  };
}
