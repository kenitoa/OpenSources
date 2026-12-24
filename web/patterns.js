export const labels = ['편안함', '즐거움', '긴장', '피곤함', '집중', '놀람'];

// Keep left/right asymmetry, but exclude gaze direction and the unused neutral slot.
const channels = [
  1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 19, 20, 21, 22, 23, 24, 25, 26,
  27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40, 41, 42,
  43, 44, 45, 46, 47, 48, 49, 50, 51,
];
const trainingHint = '서로 다른 상태 두 가지를 각각 두 번 이상 기록해 주세요.';
const holdHint = '지금 표정을 1초 동안 유지해 주세요.';

// MediaPipe left/right is relative to the person. Horizontal gaze couples the
// outward motion of one eye to the inward motion of the other.
const upper = [
  { index: 1, threshold: .34, name: '눈썹 내리기', short: '눈썹↓', sides: ['왼눈썹 내림', '오른눈썹 내림'] },
  { index: 3, threshold: .32, name: '미간 올리기', short: '미간↑' },
  { index: 4, threshold: .34, name: '눈썹 올리기', short: '눈썹↑', sides: ['왼눈썹 올림', '오른눈썹 올림'] },
  { index: 11, threshold: .46, name: '아래 보기', short: '시선↓', sides: ['왼눈 아래', '오른눈 아래'] },
  { index: 13, other: 16, threshold: .43, name: '오른쪽 보기', short: '시선→', sides: ['왼눈 안쪽', '오른눈 바깥'] },
  { index: 15, other: 14, threshold: .43, name: '왼쪽 보기', short: '시선←', sides: ['왼눈 바깥', '오른눈 안쪽'] },
  { index: 17, threshold: .46, name: '위 보기', short: '시선↑', sides: ['왼눈 위', '오른눈 위'] },
  { index: 19, threshold: .59, name: '눈 찡그리기', short: '눈 찡긋', sides: ['왼눈 찡긋', '오른눈 찡긋'] },
  { index: 21, threshold: .29, name: '눈 크게 뜨기', short: '눈 크게', sides: ['왼눈 크게 뜸', '오른눈 크게 뜸'] },
];
const lower = [
  { index: 6, threshold: .33, name: '볼 부풀리기', short: '볼 부풀림' },
  { index: 7, threshold: .36, name: '볼 올리기', short: '볼↑', sides: ['왼볼 올림', '오른볼 올림'] },
  { index: 23, threshold: .34, name: '턱 내밀기', short: '턱 내밈' },
  { index: 24, threshold: .34, name: '턱 왼쪽 이동', short: '턱←' },
  { index: 25, threshold: .29, name: '입 벌리기', short: '입 벌림' },
  { index: 26, threshold: .34, name: '턱 오른쪽 이동', short: '턱→' },
  { index: 27, threshold: .42, name: '입술 닫기', short: '입 닫음' },
  { index: 28, threshold: .34, name: '보조개', short: '보조개', sides: ['왼쪽 보조개', '오른쪽 보조개'] },
  { index: 30, threshold: .32, name: '입꼬리 내리기', short: '입꼬리↓', sides: ['왼 입꼬리 내림', '오른 입꼬리 내림'] },
  { index: 32, threshold: .34, name: '입 둥글게 벌림', short: '둥근 입' },
  { index: 33, threshold: .34, name: '입 왼쪽 이동', short: '입←' },
  { index: 34, threshold: .36, name: '아랫입술 내림', short: '아랫입술↓', sides: ['왼 아랫입술 내림', '오른 아랫입술 내림'] },
  { index: 36, threshold: .39, name: '입술 누르기', short: '입술 꾹', sides: ['왼 입술 누름', '오른 입술 누름'] },
  { index: 38, threshold: .42, name: '입술 오므리기', short: '오므림' },
  { index: 39, threshold: .34, name: '입 오른쪽 이동', short: '입→' },
  { index: 40, threshold: .38, name: '아랫입술 말기', short: '입술 말기' },
  { index: 41, threshold: .38, name: '윗입술 말기', short: '입술 말기' },
  { index: 42, threshold: .38, name: '아랫입술 올림', short: '아랫입술↑' },
  { index: 43, threshold: .38, name: '윗입술 밀어 올림', short: '윗입술↑' },
  { index: 44, threshold: .29, name: '미소', short: '미소', sides: ['왼 입꼬리 올림', '오른 입꼬리 올림'] },
  { index: 46, threshold: .38, name: '입 옆으로 당김', short: '입 당김', sides: ['왼 입술 당김', '오른 입술 당김'] },
  { index: 48, threshold: .38, name: '윗입술 올림', short: '윗입술↑', sides: ['왼 윗입술 올림', '오른 윗입술 올림'] },
  { index: 50, threshold: .34, name: '코 찡그리기', short: '코 찡긋', sides: ['왼쪽 코 찡긋', '오른쪽 코 찡긋'] },
];

const closed = { name: '두 눈 감기', short: '눈 감기' };
const leftClosed = { name: '왼눈 감기', short: '왼윙크' };
const rightClosed = { name: '오른눈 감기', short: '오른윙크' };
const smile = lower.find(cue => cue.index === 44);

// Allocate per-side descriptions once. A lone signal needs stronger evidence.
for (const cue of [...upper, ...lower]) {
  if (cue.sides) cue.sides = cue.sides.map(name => ({ name, short: cue.short }));
}

function strongest(group, scores, previous) {
  let best = null;
  let strength = 0;
  for (const cue of group) {
    // Partly closed lids can mimic downward gaze.
    if (cue.index >= 11 && cue.index <= 18 && Math.max(scores[9], scores[10]) > .33) continue;
    let movement = cue;
    let value = scores[cue.index];
    let threshold = cue.threshold;
    if (cue.sides) {
      const other = scores[cue.other ?? cue.index + 1];
      if (Math.min(value, other) >= threshold * .75) {
        value = (value + other) / 2;
      } else {
        movement = cue.sides[value > other ? 0 : 1];
        value = Math.max(value, other);
        threshold += .1;
      }
    }
    // Hysteresis avoids switching back and forth between adjacent motions.
    const excess = (value - threshold) / (1 - threshold) + (movement === previous ? .1 : 0);
    if (excess > strength) {
      strength = excess;
      best = movement;
    }
  }
  return best;
}

function closure(scores) {
  const left = scores[9], right = scores[10];
  if (Math.min(left, right) >= .46) return closed;
  if (Math.min(left, right) > .3 || Math.abs(left - right) < .21) return null;
  const squint = scores[left > right ? 19 : 20];
  if (Math.max(left, right) < (squint > .64 ? .38 : .48)) return null;
  return left > right ? leftClosed : rightClosed;
}

// Independent timers let a blink coexist with a smile without delaying either.
function createRegion() {
  let active, pending, since, confirmed, holdUntil;
  function clear() {
    active = pending = null;
    since = confirmed = holdUntil = -Infinity;
  }
  function update(next, time, fast = false) {
    if (next !== pending) {
      pending = next;
      since = time;
    }
    // A fully closed lid may appear in only one frame. Hold its label through
    // the next display refresh without extending the underlying blink score.
    if (fast && active !== next) holdUntil = time + 230;
    if (fast || (time >= holdUntil && time - since >= 60)) {
      active = pending;
      confirmed = time;
    } else if (time - confirmed >= 350) active = null;
    return active;
  }
  clear();
  return { clear, update, get active() { return active; } };
}

function distance(a, b) {
  let sum = 0;
  for (const i of channels) sum += (a[i] - b[i]) ** 2;
  return Math.sqrt(sum);
}

export function createPatterns() {
  const counts = labels.map(() => 0);
  const means = labels.map(() => new Float32Array(52));
  const sample = new Float32Array(52);
  const state = {
    expression: '', match: '', capturing: false, progress: 0, counts, message: trainingHint,
  };
  let recording = -1, frames = 0, trained = 0;
  let firstFrame, started, lastTime;
  let feedbackUntil = -Infinity;
  const upperFace = createRegion();
  const lowerFace = createRegion();
  const smileOpening = createRegion();
  let candidate = -1, candidateSince = 0;

  function cancel() {
    sample.fill(0);
    started = null;
    feedbackUntil = -Infinity;
    frames = 0;
    recording = candidate = -1;
    state.match = '';
    state.capturing = false;
    state.progress = 0;
    state.message = trained < 2 ? trainingHint : '기록한 표정과 비교하고 있어요.';
  }

  function lost() {
    const interrupted = state.capturing;
    cancel();
    if (interrupted) state.message = '기록이 중단됐어요. 얼굴을 맞추고 다시 시도해 주세요.';
    upperFace.clear();
    lowerFace.clear();
    smileOpening.clear();
    state.expression = '';
    lastTime = null;
  }

  function reset() {
    trained = 0;
    counts.fill(0);
    for (const mean of means) mean.fill(0);
    lost();
    state.message = trainingHint;
  }

  function start(label) {
    const index = labels.indexOf(label);
    if (index < 0 || state.capturing) return false;
    cancel();
    recording = index;
    state.capturing = true;
    state.message = holdHint;
    return true;
  }

  function reject(time, message) {
    cancel();
    feedbackUntil = time + 1800;
    state.message = message;
  }

  function record(scores, time) {
    started ??= time;
    if (time - started > 6000) {
      return reject(time, '표정이 계속 변해서 기록을 멈췄어요. 다시 시도해 주세요.');
    }
    if (frames && distance(scores, sample) > .35) {
      frames = 0;
      state.message = '움직임이 커요. 표정을 잠시 유지해 주세요.';
    }
    if (!frames) firstFrame = time;
    frames++;
    for (const i of channels) sample[i] += (scores[i] - sample[i]) / frames;
    state.progress = Math.min(1, frames / 7, (time - firstFrame) / 1000);
    if (state.progress < 1) return;

    // One deliberate capture gets one vote regardless of camera frame rate.
    const mean = means[recording];
    // Don't let two unrelated expressions create a prototype that matches neither.
    if (counts[recording] && distance(sample, mean) > .55) {
      return reject(time, '같은 상태의 이전 표정과 차이가 커서 기록을 보류했어요.');
    }
    const n = ++counts[recording];
    if (n === 2) trained++;
    for (const i of channels) mean[i] += (sample[i] - mean[i]) / n;
    cancel();
    state.progress = 1;
  }

  function compare(scores, time) {
    let best = Infinity, next = Infinity, index = -1;
    for (let i = 0; i < labels.length; i++) {
      if (!counts[i]) continue;
      const d = distance(scores, means[i]);
      if (d < best) {
        next = best;
        best = d;
        index = i;
      } else if (d < next) next = d;
    }
    // A single example may rule out a competing label, but cannot produce a match.
    if (best > .35 || next - best < .15 || counts[index] < 2) index = -1;
    if (candidate !== index) {
      candidate = index;
      candidateSince = time;
    }
    state.match = index >= 0 && time - candidateSince >= 200 ? labels[index] : '';
    state.message = index < 0 ? '뚜렷하게 일치하는 기록이 없어요.' : '이전에 기록한 표정과 비교한 결과예요.';
  }

  function update(scores, time, canCompare = true) {
    if (scores?.length !== 52 || !Number.isFinite(time)) return lost();
    for (let i = 1; i < scores.length; i++) {
      if (!(scores[i] >= 0 && scores[i] <= 1)) return lost();
    }
    if (lastTime != null && (time <= lastTime || time - lastTime >= 350)) lost();
    lastTime = time;
    const previousTop = upperFace.active;
    const previousBottom = lowerFace.active;
    const blink = closure(scores);
    // One eyelid may lead a blink by a frame. Only bilateral closure can
    // bypass the normal confirmation delay.
    const fast = blink === closed && Math.min(scores[9], scores[10]) >= .62;
    const top = upperFace.update(blink || strongest(upper, scores, previousTop), time, fast);
    // Both paths must use the same smile cue. Jaw motion can change the
    // description without restarting the smile confirmation timer.
    const mouth = Math.min(scores[44], scores[45]) > .36 ? smile : strongest(lower, scores, previousBottom);
    const bottom = lowerFace.update(mouth, time);
    const wasOpen = smileOpening.active;
    const open = smileOpening.update(mouth === smile && scores[25] > (wasOpen ? .25 : .35), time);
    if (top !== previousTop || bottom !== previousBottom || open !== wasOpen || !state.expression) {
      if (top && bottom) state.expression = top.short + '·' + bottom.short;
      else if (bottom === smile && open) state.expression = '입을 벌린 미소';
      else state.expression = top?.name || bottom?.name || '움직임이 작아요';
    }
    if (!canCompare) {
      candidate = -1;
      state.match = '';
    } else if (state.capturing) record(scores, time);
    else if (trained >= 2 && time >= feedbackUntil) compare(scores, time);
  }

  return { state, start, update, cancel, lost, reset };
}
