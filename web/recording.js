import { byId, text, download } from './ui.js';

const initialNote = '녹음은 선택 사항이며 최대 60초예요.';

function setSource(player, blob) {
  if (player.hasAttribute('src')) {
    player.pause();
    URL.revokeObjectURL(player.src);
    player.removeAttribute('src');
    player.load();
  }
  if (blob) player.src = URL.createObjectURL(blob);
}

export function createRecording(mic, onStart) {
  const dialog = byId('playback');
  const original = byId('original');
  const processed = byId('processed');
  const preset = byId('preset');
  const filter = byId('filter');
  const indicator = byId('record-indicator');
  const controls = document.querySelectorAll('[data-rec]');
  const review = [byId('listen'), byId('devices-listen')];
  let live = false;
  let locked = false;
  let stopping = false;
  let raw;
  let filtered;
  let filename;
  let note = initialNote;
  let nextPreset = preset.value;
  let lastSecond = -1;

  function pause() {
    original.pause();
    processed.pause();
  }

  function update(isLive, isLocked = false) {
    if (live === isLive && locked === isLocked && lastSecond === Math.floor(mic.elapsed)) return;
    live = isLive;
    locked = isLocked;
    render();
  }

  function render() {
    const active = mic.recording;
    lastSecond = Math.floor(mic.elapsed);
    const disabled = stopping || (!active && (!live || locked));
    for (const button of controls) {
      button.disabled = disabled;
      button.setAttribute('aria-pressed', String(active));
      const caption = active ? '녹음 정지' : raw ? '다시 녹음' : '녹음 시작';
      if (button.textContent !== caption) button.textContent = caption;
    }
    indicator.hidden = !active;
    indicator.disabled = stopping;
    if (active) text('record-indicator', '녹음 정지 · ' + lastSecond + '초');
    for (const button of review) button.disabled = !raw || active;
    let message = note;
    if (stopping) message = '마지막 녹음 구간을 정리하고 있어요.';
    else if (active) message = '녹음 중 · ' + lastSecond + '초 / 60초';
    text('rec-note', message);
    text('devices-record-note', message);
  }

  function resetFilter() {
    filtered = null;
    setSource(processed, null);
    byId('filtered').hidden = true;
    text('filter', '보정하기');
    text('filter-note', '');
    filter.disabled = preset.disabled = false;
  }

  function recorded(blob, stats) {
    stopping = false;
    raw = blob;
    filename = 'motion-camera-' + Date.now();
    resetFilter();
    preset.value = nextPreset;
    setSource(original, raw);
    if (raw) {
      const duration = stats.duration.toFixed(1) + '초';
      const status = stats.flushComplete ? '녹음 완료' : '일부 구간 누락';
      note = status + ' · ' + duration + ' · 다시 녹음하면 이전 녹음이 지워져요.';
      text('take-info', status + ' · ' + duration + ' · ' + stats.sampleRate / 1000 + ' kHz · 모노');
    } else note = '녹음된 소리가 없어요. 입력을 확인하고 다시 녹음해 주세요.';
    render();
  }

  function toggle() {
    if (stopping) return;
    if (mic.recording) {
      stopping = true;
      mic.stopRecording();
    } else if (live && !locked && mic.startRecording()) {
      raw = null;
      setSource(original, null);
      resetFilter();
      onStart?.();
    }
    render();
  }

  for (const button of controls) button.addEventListener('click', toggle);
  indicator.addEventListener('click', toggle);
  for (const button of review) button.addEventListener('click', () => dialog.showModal());
  dialog.addEventListener('close', pause);
  original.addEventListener('play', () => processed.pause());
  processed.addEventListener('play', () => original.pause());
  byId('save-raw').addEventListener('click', () => download(raw, filename + '.wav'));
  byId('save-filtered').addEventListener('click', () => download(filtered, filename + '-' + preset.value + '.wav'));
  byId('clear-take').addEventListener('click', () => {
    mic.clearRecording();
    raw = null;
    setSource(original, null);
    resetFilter();
    dialog.close();
    note = initialNote;
    render();
  });

  preset.addEventListener('change', resetFilter);
  filter.addEventListener('click', async () => {
    const take = raw;
    filter.disabled = preset.disabled = true;
    text('filter-note', '잡음을 줄이고 음량을 조절하고 있어요.');
    try {
      const blob = await mic.filter(preset.value);
      if (take !== raw) return;
      filtered = blob;
      setSource(processed, filtered);
      byId('filtered').hidden = false;
      text('filter', '보정 완료');
      nextPreset = mic.stats.suggestedPreset;
      text('filter-note', nextPreset !== preset.value
        ? '보정 후 음량이 많이 줄었어요. 다음 녹음에는 약한 보정을 추천해요.'
        : '원본과 보정본을 번갈아 들어 보세요.');
    } catch (error) {
      if (take === raw && error.name !== 'AbortError') text('filter-note', '보정하지 못했어요. 다시 시도해 주세요.');
    } finally {
      if (take === raw) {
        filter.disabled = !!filtered;
        preset.disabled = false;
      }
    }
  });

  render();
  return { update, recorded, pause };
}
