import assert from 'node:assert/strict';
import test from 'node:test';
import { createCalibration } from '../web/calibration.js';
import { guidePoints } from '../web/guide-points.js';
import { cueCount, refineScores } from '../web/landmark-motion.js';
import { createPoseTracker } from '../web/pose.js';

// Keep profile tests in memory even when the runtime supports Web Storage.
const storage = new Map();
Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: {
  getItem: key => storage.get(key) ?? null,
  setItem: (key, value) => storage.set(key, value),
  removeItem: key => storage.delete(key),
} });

function frame() {
  const face = new Float32Array(478 * 2);
  face.set(guidePoints.map(n => n / 1000));
  face[2 * 14 + 1] = face[2 * 13 + 1];
  for (const [iris, inner, outer] of [[468, 133, 33], [473, 362, 263]]) {
    for (let i = 0; i < 2; i++) face[2 * iris + i] = (face[2 * inner + i] + face[2 * outer + i]) / 2;
  }
  return {
    face, aspect: 1, time: 0, count: 1, luma: 100,
    scores: new Float32Array(52), depth: new Float32Array(478),
    matrix: Float32Array.of(1,0,0,0, 0,1,0,0, 0,0,1,0, 0,0,0,1),
  };
}

function yaw(data, degrees) {
  const angle = degrees * Math.PI / 180;
  data.matrix[0] = data.matrix[10] = Math.cos(angle);
  data.matrix[8] = Math.sin(angle);
  data.matrix[2] = -data.matrix[8];
}

test('small pose variations are damped without freezing a fast turn or re-entry', () => {
  const data = frame();
  const tracker = createPoseTracker();
  const pose = tracker.update(data);
  data.time += 33;
  yaw(data, 1);
  data.face[2] += .002;
  assert.equal(tracker.update(data), pose);
  assert.ok(pose.rotation[1] > 0 && pose.rotation[1] < .4);
  assert.ok(pose.xyz[3] > .5 && pose.xyz[3] < .501);
  data.time += 33;
  yaw(data, 24);
  tracker.update(data);
  assert.ok(pose.rotation[1] > 23 && Math.abs(pose.rawRotation[1] - 24) < .001);
  data.time += 350;
  yaw(data, 0);
  assert.equal(tracker.update(data).rotation[1], 0);
  tracker.reset();
  assert.ok(pose.xyz.every(n => n === 0));
});

test('a missing or collapsed transform cannot become a neutral profile', () => {
  const tracker = createPoseTracker();
  const calibration = createCalibration();
  const data = frame();
  data.matrix.fill(0, 4, 12);
  for (let i = 0; i < 48; i++) {
    if (i === 24) data.matrix = null;
    const pose = tracker.update(data);
    assert.equal(pose, null);
    calibration.update(data, 1, pose);
    data.time += 80;
  }
  assert.equal(calibration.state.ready, false);
  assert.equal(calibration.state.progress, 0);
  assert.equal(calibration.state.usable, false);
});

test('a rehearsal keeps the current baseline stable until automatic learning resumes', () => {
  const tracker = createPoseTracker();
  const calibration = createCalibration();
  const data = frame();
  for (let i = 0; i < 42; i++) {
    data.time += 80;
    calibration.update(data, 1, tracker.update(data), true);
  }
  assert.equal(calibration.state.capturing, false);
  assert.equal(calibration.state.ready, false);
  for (let i = 0; i < 42; i++) {
    data.time += 80;
    calibration.update(data, 1, tracker.update(data));
  }
  assert.equal(calibration.state.ready, true);
  data.time += 80;
  calibration.update(data, 1, tracker.update(data), true);
  assert.equal(calibration.state.adapting, false);
});

test('a brief invalid observation pauses calibration without discarding valid measurements', () => {
  const tracker = createPoseTracker();
  const calibration = createCalibration();
  const data = frame();
  for (let i = 0; i < 38; i++) {
    const progress = calibration.state.progress;
    const pose = i === 10 ? null : tracker.update(data);
    calibration.update(data, 1, pose);
    if (!pose) assert.equal(calibration.state.progress, progress);
    data.time += 80;
  }
  assert.ok(calibration.state.ready && calibration.state.usable);
  // Jaw displacement is only available from a fitted geometry profile.
  for (const i of [152, 175, 199]) data.face[i * 2] += .08;
  const scores = calibration.update(data, 1, tracker.update(data));
  assert.ok(scores[24] > .9 && scores[26] === 0);
  data.time += 80;
  data.luma = 2;
  calibration.update(data, 1, tracker.update(data));
  assert.equal(calibration.state.usable, false);
  calibration.lost();
  assert.ok(scores.every(n => n === 0));
});

test('equal proportional narrowing of asymmetric eyes is distinct from a wink', () => {
  const neutral = new Float32Array(cueCount);
  neutral.set([.16, .34]);
  const cues = neutral.slice();
  const noise = new Float32Array(cueCount);
  const scores = new Float32Array(52);
  cues.set([.09, .19125]);
  refineScores(scores, cues, neutral, noise);
  assert.ok(scores[9] < .1 && scores[10] < .1);
  cues.set([.02, .34]);
  scores[11] = scores[12] = .8;
  refineScores(scores, cues, neutral, noise);
  assert.ok(scores[9] > .9 && scores[10] < .1);
  assert.ok(scores[11] === 0 && scores[12] > .7);
});

test('a toothy smile needs additional separation or jaw evidence for an open smile', () => {
  const cues = new Float32Array(cueCount);
  cues.set([.25, .25, .2]);
  const scores = new Float32Array(52);
  scores[44] = scores[45] = .85;
  refineScores(scores, cues, null);
  assert.ok(scores[25] < .29);
  scores[25] = .45;
  refineScores(scores, cues, null);
  assert.ok(scores[25] > .44);
  scores[25] = 0;
  cues[2] = .45;
  refineScores(scores, cues, null);
  assert.ok(scores[25] > .85);
});

test('only an opted-in neutral profile is restored, with no camera frames', () => {
  const tracker = createPoseTracker();
  const calibration = createCalibration();
  const data = frame();
  for (let i = 0; i < 36; i++) {
    calibration.update(data, 1, tracker.update(data));
    data.time += 80;
  }
  assert.ok(calibration.state.ready);
  assert.equal(storage.size, 0);
  calibration.setRemember(true);
  calibration.stop();
  const [profile] = storage.values();
  assert.deepEqual(Object.keys(JSON.parse(profile)).sort(), ['after', 'anchor', 'baseline', 'before', 'cues', 'noise']);
  const restored = createCalibration();
  assert.ok(restored.state.ready && restored.state.remember);
  restored.reset();
  assert.equal(storage.size, 0);
});

test('a steady resting brow and closed lips can calibrate, a held smile cannot', () => {
  const tracker = createPoseTracker();
  const calibration = createCalibration();
  const data = frame();
  data.scores[1] = .46;
  data.scores[2] = .42;
  data.scores[36] = .43;
  data.scores[41] = .37;
  for (let i = 0; i < 72; i++) {
    data.scores[44] = data.scores[45] = i < 36 ? .8 : 0;
    calibration.update(data, 1, tracker.update(data));
    data.time += 80;
    if (i < 36) assert.equal(calibration.state.progress, 0);
  }
  assert.ok(calibration.state.ready);
  assert.ok(calibration.state.after < calibration.state.before);
});

function calibratedFace() {
  const calibration = createCalibration();
  const tracker = createPoseTracker();
  const data = frame();
  function sample() {
    data.time += 80;
    return calibration.update(data, data.aspect, tracker.update(data));
  }
  for (let i = 0; i < 32; i++) sample();
  assert.ok(calibration.state.ready && calibration.state.usable);
  return { face: data.face, model: data.scores, sample, calibration };
}

const eyes = [
  [[385, 380], [386, 374], [387, 373]],
  [[158, 153], [159, 145], [160, 144]],
];

function narrow(face, side, fractionOpen) {
  for (const [top, bottom] of eyes[side]) {
    const y = 2 * top + 1;
    face[y] += (face[2 * bottom + 1] - face[y]) * (1 - fractionOpen);
  }
}

test('each raised corner and partial wink registers on its own side with zero model scores', () => {
  for (const [side, corner] of [[0, 291], [1, 61]]) {
    const { face, sample } = calibratedFace();
    face[2 * corner + 1] -= .025;
    const smile = sample();
    assert.ok(smile[44 + side] > .6 && smile[45 - side] < .1);
    narrow(face, side, .4);
    const wink = sample();
    assert.ok(wink[9 + side] > .7 && wink[10 - side] < .1);
    assert.ok(wink[44 + side] > .6);
  }
});

test('opening the jaw or lifting the whole mouth does not raise the smile scores', () => {
  for (const jawOnly of [true, false]) {
    const { face, sample } = calibratedFace();
    if (jawOnly) face[2 * 14 + 1] += .12;
    else for (const i of [13, 14, 61, 291]) face[2 * i + 1] -= .025;
    const scores = sample();
    assert.ok(scores[44] < .1 && scores[45] < .1);
    assert.ok(jawOnly ? scores[25] > .4 : scores[25] < .1);
  }
});

test('a bilateral blink preserves inner brow movement and an open smile', () => {
  const { face, model, sample } = calibratedFace();
  for (const side of [0, 1]) narrow(face, side, .2);
  model[3] = .65;
  for (const corner of [291, 61]) face[2 * corner + 1] -= .025;
  face[2 * 13 + 1] -= .03;
  face[2 * 14 + 1] += .09;
  const scores = sample();
  assert.ok(scores[9] > .9 && scores[10] > .9);
  assert.ok(scores[44] > .6 && scores[45] > .6);
  assert.ok(scores[3] > .6 && scores[25] > .4);
});

test('a legacy 22-cue profile retains both its neutral values and its noise offsets', t => {
  t.after(() => storage.clear());
  calibratedFace().calibration.setRemember(true);
  const [[key, raw]] = storage;
  const profile = JSON.parse(raw);
  const neutral = profile.cues.slice(0, 22);
  const noise = Array.from({ length: 22 }, (_, i) => Math.fround((i + 1) / 10000));
  profile.cues = [...neutral, ...noise];
  storage.set(key, JSON.stringify(profile));
  const restored = createCalibration();
  assert.ok(restored.state.ready && restored.state.remember);
  restored.setRemember(true);
  const { cues } = JSON.parse(storage.get(key));
  assert.deepEqual(cues.slice(0, 22), neutral);
  assert.deepEqual(cues.slice(cues.length / 2, cues.length / 2 + 22), noise);
});
