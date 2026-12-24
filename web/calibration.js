import { cueCount, measureCues, neutralGuidance, refineScores } from './landmark-motion.js';

const channels = 52; // MediaPipe slot 0 is unused.
const stride = channels + cueCount;
const referenceFrames = 18;
const validationFrames = 6;
const windowSize = referenceFrames + validationFrames;
const profileKey = 'motion-camera.calibration.v1';
const maxDrift = .025;
const maxBaseline = .68;
const legacyCues = 22; // Profiles saved before the lip midpoint was measured.

function median(values) {
  values.sort();
  const middle = values.length / 2;
  return (values[middle - 1] + values[middle]) / 2;
}

function corrected(value, baseline, noise) {
  const threshold = baseline + 1.25 * noise;
  return Math.max(0, value - threshold) / (1 - threshold);
}

function qualityIssue({ face, luma }, aspect, pose, measured) {
  if (!(luma >= 8 && luma < 240)) return '얼굴에 비치는 빛을 조절해 주세요.';
  const width = face[2 * 263] - face[2 * 33];
  const height = face[2 * 152 + 1] - face[2 * 10 + 1];
  if (!(height >= .22 && width * aspect >= .105)) return '카메라에 조금 더 가까이 와 주세요.';
  if (!(face[2 * 234] > 0 && face[2 * 454] < 1 &&
        face[2 * 10 + 1] > 0 && face[2 * 152 + 1] < 1)) {
    return '얼굴 전체를 화면 중앙에 맞춰 주세요.';
  }
  const rotation = pose?.rawRotation ?? pose?.rotation;
  if (!measured || !rotation || Math.abs(rotation[0]) >= 30 ||
      Math.abs(rotation[1]) >= 30 || Math.abs(rotation[2]) >= 25) {
    return '눈과 입이 보이도록 정면을 봐 주세요.';
  }
  return '';
}

// Reject held expressions as well as motion. A deliberately requested neutral
// capture allows more variation in resting brow, eyelid and mouth positions.
function guidance({ face, scores }, aspect, automatic) {
  const width = face[2 * 263] - face[2 * 33];
  const height = face[2 * 152 + 1] - face[2 * 10 + 1];
  const eyeMidpoint = (face[2 * 263] + face[2 * 33]) / 2;
  const eyeSlope = (face[2 * 263 + 1] - face[2 * 33 + 1]) / (width * aspect);
  const noseLevel = (face[3] - face[2 * 10 + 1]) / height;
  if (!(Math.abs(face[2] - eyeMidpoint) < width * .18 &&
        Math.abs(eyeSlope) < .24 && noseLevel > .35 && noseLevel < .72)) {
    return '고개를 바로 세우고 정면을 봐 주세요.';
  }
  if (Math.max(scores[9], scores[10]) > (automatic ? .38 : .55)) {
    return '눈을 편하게 떠 주세요.';
  }
  if (scores[25] > (automatic ? .18 : .3) ||
      Math.max(scores[38], scores[44], scores[45]) > (automatic ? .24 : .42)) {
    return '입을 가볍게 다물고 힘을 빼 주세요.';
  }
  for (let i = 1; i < channels; i++) {
    // Resting brow height, lid shape and closed lips can produce nonzero
    // scores. Still require open eyes, a relaxed mouth and stable samples.
    let limit = automatic ? .36 : .6;
    if (automatic && i <= 2 && Math.abs(scores[1] - scores[2]) < .2) limit = .56;
    if (automatic && i >= 11 && i <= 18) limit = .52;
    if (i === 19 || i === 20) limit = automatic ? .61 : maxBaseline;
    if ((i === 36 || i === 37) && scores[25] < .08) limit = .6;
    if (automatic && (i === 40 || i === 41) && scores[25] < .08) limit = .48;
    if (scores[i] > limit) return '표정에 힘을 빼고 정면을 봐 주세요.';
  }
  return '';
}

function validProfile(profile) {
  const valid = (values, max) => Array.isArray(values) && values.length === channels &&
    values.every(v => Number.isFinite(v) && v >= 0 && v <= max);
  if (profile?.cues !== undefined) {
    const cues = profile.cues;
    if (!Array.isArray(cues) || (cues.length !== cueCount * 2 && cues.length !== legacyCues * 2) ||
        !cues.every((v, i) => Number.isFinite(v) && Math.abs(v) < 45 && (i < cues.length / 2 || v >= 0))) return false;
  }
  return valid(profile?.anchor, maxBaseline + .001) && valid(profile.baseline, maxBaseline + maxDrift + .001) &&
    valid(profile.noise, .051) && profile.baseline.every((v, i) => Math.abs(v - profile.anchor[i]) <= maxDrift + .001) &&
    Number.isFinite(profile.before) && profile.before >= 0 && profile.before <= 100 &&
    Number.isFinite(profile.after) && profile.after >= 0 && profile.after <= 100;
}

export function createCalibration() {
  const state = {
    ready: false, capturing: false, automatic: false, adapting: false, usable: false,
    progress: 0, reason: '', before: 0, after: 0, remember: false, storageError: '',
  };
  const anchor = new Float32Array(channels);
  const baseline = new Float32Array(channels);
  const noise = new Float32Array(channels);
  const output = new Float32Array(channels);
  const smoothed = new Float32Array(channels);
  const cues = new Float32Array(cueCount);
  const cueProfile = new Float32Array(2 * cueCount);
  const neutral = cueProfile.subarray(0, cueCount);
  const deviation = cueProfile.subarray(cueCount);
  let hasReference = false;
  let measuredFrames = 0;
  let samples = null;
  let collected = 0;
  let paused = false;
  let lastTime = null;
  let lastSample = -Infinity;
  let stableSince = null;
  let previousX, previousY;
  let dirty = false;
  let saved = null;

  function readStored() {
    const text = localStorage.getItem(profileKey);
    return text?.length > 6144 ? '' : text;
  }

  function restore() {
    try {
      saved = readStored();
      if (saved === null) return;
      const profile = JSON.parse(saved);
      if (!validProfile(profile)) throw new Error();
      anchor.set(profile.anchor);
      baseline.set(profile.baseline);
      noise.set(profile.noise);
      if (profile.cues) {
        const count = profile.cues.length / 2;
        for (let i = 0; i < count; i++) {
          neutral[i] = profile.cues[i];
          deviation[i] = profile.cues[i + count];
        }
        hasReference = true;
      }
      state.before = profile.before;
      state.after = profile.after;
      state.ready = state.remember = true;
    } catch {
      if (saved !== null) state.storageError = '저장된 보정값을 읽을 수 없어 새로 학습해요.';
    }
  }

  function save() {
    if (!state.remember || !state.ready || !dirty) return;
    try {
      // Another app window may have cleared or replaced this profile.
      const current = readStored();
      if (current !== saved) {
        saved = current;
        state.remember = false;
        state.storageError = '다른 창에서 보정값을 변경해 이번 설정은 저장하지 않았어요.';
        return;
      }
      const profile = JSON.stringify({
        anchor: Array.from(anchor), baseline: Array.from(baseline), noise: Array.from(noise),
        cues: hasReference ? Array.from(cueProfile) : undefined,
        before: state.before, after: state.after,
      });
      localStorage.setItem(profileKey, profile);
      saved = profile;
      dirty = false;
      state.storageError = '';
    } catch {
      state.remember = false;
      state.storageError = '보정값을 저장할 수 없어 이번 세션에서만 사용해요.';
    }
  }

  function setRemember(enabled) {
    state.storageError = '';
    state.remember = enabled;
    if (enabled) {
      dirty = true;
      save();
    } else {
      try {
        localStorage.removeItem(profileKey);
        saved = null;
      } catch {
        state.storageError = '이 기기에 저장된 보정값을 삭제하지 못했어요.';
      }
    }
  }

  function clearWindow() {
    collected = 0;
    measuredFrames = 0;
    if (!hasReference) cueProfile.fill(0);
    lastSample = -Infinity;
    stableSince = null;
    state.adapting = false;
    state.progress = 0;
    samples?.fill(0);
  }

  function start() {
    clearWindow();
    samples ??= new Float32Array(windowSize * stride);
    paused = false;
    state.capturing = true;
    state.automatic = false;
    state.reason = '';
  }

  function cancel() {
    clearWindow();
    samples = null;
    paused = true;
    state.capturing = state.automatic = false;
    state.reason = '';
  }

  function pause() {
    stableSince = null;
    state.usable = state.adapting = false;
  }

  function lost() {
    clearWindow();
    state.usable = false;
    lastTime = null;
    previousX = previousY = undefined;
    output.fill(0);
    smoothed.fill(0);
    cues.fill(0);
    if (state.capturing) state.reason = '한 사람의 얼굴을 정면으로 보여 주세요.';
  }

  function stop() {
    save();
    cancel();
    paused = false;
    state.usable = false;
    lastTime = null;
    previousX = previousY = undefined;
    output.fill(0);
    smoothed.fill(0);
    cues.fill(0);
    if (!state.remember) {
      hasReference = false;
      cueProfile.fill(0);
      anchor.fill(0);
      baseline.fill(0);
      noise.fill(0);
      state.ready = false;
      state.before = state.after = 0;
      dirty = false;
    }
  }

  function reset() {
    setRemember(false);
    stop();
  }

  function fit() {
    const values = new Float32Array(referenceFrames);
    hasReference = true;
    for (let i = 1; i < stride; i++) {
      for (let j = 0; j < referenceFrames; j++) values[j] = samples[j * stride + i];
      const center = median(values);
      for (let j = 0; j < referenceFrames; j++) values[j] = Math.abs(values[j] - center);
      // Median absolute deviation limits the effect of brief tracking errors.
      const spread = 1.4826 * median(values);
      if (i < channels) {
        noise[i] = Math.min(.05, spread);
        anchor[i] = baseline[i] = center;
      } else {
        neutral[i - channels] = center;
        deviation[i - channels] = spread;
      }
    }
    let before = 0, after = 0;
    for (let j = referenceFrames; j < windowSize; j++) {
      const offset = j * stride;
      for (let i = 1; i < channels; i++) {
        const value = samples[offset + i];
        before += value;
        output[i] = corrected(value, baseline[i], noise[i]);
      }
      refineScores(output, samples.subarray(offset + channels, offset + stride), neutral, deviation);
      for (let i = 1; i < channels; i++) after += output[i];
    }
    const scale = 100 / (validationFrames * (channels - 1));
    state.before = before * scale;
    state.after = after * scale;
    state.ready = dirty = true;
    cancel();
    state.progress = 1;
    save();
  }

  function adapt(scores, elapsed) {
    for (let i = 1; i < channels; i++) {
      const tolerance = Math.min(.09, Math.max(.045, noise[i] * 3));
      if (Math.abs(scores[i] - baseline[i]) > tolerance) return false;
    }
    // A long-held subtle expression cannot drift farther than the initial cap.
    const weight = 1 - Math.exp(-elapsed / 20000);
    for (let i = 1; i < channels; i++) {
      const change = scores[i] - baseline[i];
      const next = baseline[i] + weight * change;
      baseline[i] = Math.max(anchor[i] - maxDrift, Math.min(anchor[i] + maxDrift, next));
      noise[i] += weight * (Math.min(.05, Math.abs(change) * 1.2533) - noise[i]);
    }
    dirty = true;
    return true;
  }

  function learn(data, aspect, elapsed, issue) {
    const { time, face, scores } = data;
    let reason = issue || guidance(data, aspect, state.automatic) || neutralGuidance(cues);
    const span = (face[2 * 263] - face[2 * 33]) * aspect;
    if (!reason && lastTime !== null && Math.hypot((face[2] - previousX) * aspect, face[3] - previousY) > span * .06) {
      reason = '고개를 잠시 고정해 주세요.';
    }
    if (!reason && collected) {
      // A noisy first frame should not define the entire capture. Use only
      // accepted training frames, keeping the six validation frames separate.
      const count = Math.min(collected, referenceFrames);
      for (let i = 1; i < channels; i++) {
        let sum = 0;
        for (let j = 0; j < count; j++) sum += samples[j * stride + i];
        if (Math.abs(scores[i] - sum / count) > .16) {
          reason = '같은 표정을 잠시 유지해 주세요.';
          break;
        }
      }
    }
    previousX = face[2];
    previousY = face[3];
    state.reason = state.capturing ? reason : '';
    state.adapting = false;
    if (reason) {
      stableSince = null;
      if (collected && time - lastSample > 700) clearWindow();
      return;
    }
    stableSince ??= time;
    if (state.capturing) {
      if (time - stableSince < (collected ? 100 : 300) || time - lastSample < 62) return;
      samples.set(scores, collected * stride);
      samples.set(cues, collected * stride + channels);
      lastSample = time;
      state.progress = ++collected / windowSize;
      if (collected === windowSize) fit();
    } else if (time - stableSince >= 700) {
      state.adapting = adapt(scores, elapsed);
      if (!state.adapting) stableSince = null;
      // Older saved profiles have scores only. Learn the missing measurements
      // passively from stable frames matching that person's existing baseline.
      else if (!hasReference) {
        measuredFrames++;
        for (let i = 0; i < cueCount; i++) {
          const delta = cues[i] - neutral[i];
          neutral[i] += delta / measuredFrames;
          deviation[i] += delta * (cues[i] - neutral[i]);
        }
        if (measuredFrames === referenceFrames) {
          for (let i = 0; i < cueCount; i++) deviation[i] = Math.sqrt(Math.max(0, deviation[i]) / measuredFrames);
          hasReference = true;
        }
      }
    }
  }

  // The returned scores share storage until the next update. History owners copy them.
  function update(data, aspect = data?.aspect ?? 1, pose = null, hold = false) {
    const { time, scores } = data ?? {};
    if (!data?.face || (data.count ?? 1) !== 1 || scores?.length !== channels ||
        !Number.isFinite(time) || !scores.every(value => Number.isFinite(value) && value >= 0 && value <= 1)) {
      lost();
      return output;
    }
    if (lastTime !== null && (time <= lastTime || time - lastTime >= 350)) lost();
    if (!hold && !state.ready && !state.capturing && !paused) {
      start();
      state.automatic = true;
    }
    const elapsed = time - lastTime;
    const capturing = state.capturing;
    const measured = measureCues(data, pose, cues);
    const issue = qualityIssue(data, aspect, pose, measured);
    state.usable = !issue;
    if (hold) pause();
    else if (capturing || state.ready) learn(data, aspect, elapsed, issue);
    // Follow sudden blinks immediately. Damp small changes using elapsed time.
    const fresh = lastTime === null || (capturing && !state.capturing);
    const retention = fresh ? 0 : Math.exp(-elapsed / 100);
    for (let i = 1; i < channels; i++) {
      const target = corrected(scores[i], baseline[i], noise[i]);
      const difference = target - smoothed[i];
      const motion = Math.min(1, Math.abs(difference) / .22);
      smoothed[i] += difference * (1 - retention * (1 - motion * motion));
    }
    output.set(smoothed);
    if (measured) refineScores(output, cues, hasReference ? neutral : null, deviation);
    lastTime = time;
    return output;
  }

  restore();
  return { state, update, start, cancel, setRemember, pause, lost, reset, stop };
}
