const storageKey = 'motion-camera.mic-profiles.v1';
const duration = 3000;
const minimumDb = 20 * Math.log10(.003);
const maximumDb = -20;
const initial = '주변 소리와 말소리를 각각 3초씩 측정해요.';
const labels = { quiet: '주변 소리', voice: '말소리' };

function readProfiles() {
  const raw = localStorage.getItem(storageKey);
  if (!raw) return [];
  if (raw.length > 4096) throw new Error();
  const profiles = JSON.parse(raw);
  if (!Array.isArray(profiles)) throw new Error();
  return profiles.filter(p => p?.version === 1 && typeof p.device === 'string' &&
    Number.isFinite(p.thresholdDb) && p.thresholdDb >= minimumDb && p.thresholdDb <= maximumDb);
}

// Fit one energy threshold from two labelled recordings. Further recordings
// are held out, so the training levels never validate their own threshold.
export function createMicProfile() {
  const state = { collecting: '', progress: 0, thresholdDb: null, message: initial, saved: false };
  const levels = new Float32Array(96);
  let device = null;
  let start = 0;
  let count = 0;
  let lastTime = -Infinity;
  let quiet;
  let voice;
  let candidate;

  function cancel() {
    if (state.collecting) state.message = '측정을 멈췄어요. 마이크 입력을 확인하고 다시 시도하세요.';
    state.collecting = '';
    state.progress = 0;
    count = 0;
  }

  function reset() {
    cancel();
    quiet = voice = candidate = undefined;
    state.saved = false;
    state.thresholdDb = null;
    state.message = initial;
  }

  function select(deviceId) {
    cancel();
    if (device && device === deviceId) return;
    reset();
    device = deviceId;
    if (!device) return;
    try {
      const profile = readProfiles().find(p => p.device === device);
      if (!profile) return;
      state.thresholdDb = profile.thresholdDb;
      state.saved = true;
      state.message = '이 마이크에 저장된 감도를 적용했어요.';
    } catch {
      state.message = '저장된 감도를 불러올 수 없어 기본값을 적용했어요.';
    }
  }

  function save(enabled) {
    if (!device) {
      state.saved = false;
      state.message = '입력 장치를 확인한 다음 설정을 저장해 주세요.';
      return;
    }
    state.saved = enabled;
    if (enabled && state.thresholdDb === null) return;
    try {
      const profiles = readProfiles().filter(p => p.device !== device);
      if (enabled) profiles.unshift({ version: 1, device, thresholdDb: state.thresholdDb });
      if (profiles.length) localStorage.setItem(storageKey, JSON.stringify(profiles.slice(0, 4)));
      else localStorage.removeItem(storageKey);
    } catch {
      state.saved = false;
      state.message = enabled ? '감도를 저장할 수 없어 이번에만 적용해요.' : '저장된 감도를 삭제하지 못했어요.';
    }
  }

  function clear() {
    reset();
    if (device) save(false);
  }

  function begin(label, time) {
    if (state.collecting || !Object.hasOwn(labels, label) || !Number.isFinite(time)) return false;
    start = time;
    lastTime = time - 1;
    count = 0;
    state.progress = 0;
    state.collecting = label;
    state.message = label === 'quiet' ? '말을 멈추고 주변 소리만 들려주세요.' : '평소 목소리로 한 문장을 읽어 주세요.';
    return true;
  }

  function assess(label) {
    state.collecting = '';
    state.progress = 1;
    if (count < 45) {
      state.message = '입력 표본이 부족해요. 연결을 확인하고 다시 측정해 주세요.';
      return;
    }
    const sorted = levels.subarray(0, count).sort();
    if (label === 'quiet') quiet = sorted[Math.floor(count * .9)];
    else voice = sorted[Math.floor(count * .4)];
    if (quiet == null || voice == null) {
      const next = quiet == null ? labels.quiet : labels.voice;
      state.message = next + (candidate == null ? '를 측정해 주세요.' : '를 다시 측정하면 검증을 마쳐요.');
      return;
    }
    if (candidate == null) {
      if (voice - quiet >= 8 && voice > minimumDb && quiet < maximumDb) {
        candidate = Math.min(maximumDb, Math.max(minimumDb, (quiet + voice) / 2));
        state.message = '검증을 위해 주변 소리와 말소리를 한 번씩 더 측정해 주세요.';
      } else state.message = '두 소리의 차이가 작아요. 주변을 조용히 하고 두 항목을 다시 측정해 주세요.';
    } else {
      if (quiet < candidate && voice > candidate) {
        state.thresholdDb = candidate;
        state.message = '새 표본으로 감도를 검증했어요. 적용 기준 ' + candidate.toFixed(1) + ' dBFS';
        if (state.saved) save(true);
      } else state.message = '새 표본에서 두 소리를 구분하기 어려워 기존 감도를 유지해요.';
      candidate = undefined;
    }
    quiet = voice = undefined;
  }

  function observe({ time, db, speech }) {
    if (state.collecting && time >= start && time > lastTime && Number.isFinite(db)) {
      lastTime = time;
      state.progress = Math.min(1, (time - start) / duration);
      if (state.progress === 1) assess(state.collecting);
      else if (count < levels.length) levels[count++] = db;
    }
    return speech;
  }

  return { state, select, begin, observe, cancel, clear, save };
}
