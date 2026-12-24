import assert from 'node:assert/strict';
import test from 'node:test';
import { createTrackingState } from '../web/tracking-state.js';

function setup() {
  const log = [];
  const state = createTrackingState({
    sample: data => log.push(data.time),
    pause: missed => log.push(missed ? 'miss' : 'expired'),
    lost: reason => log.push(reason),
  }, 0);
  function deliver(time, count = 1, latency = 0, visible = true) {
    state.frame(time);
    state.result({ time, count, face: count === 1 && visible }, time + latency);
  }
  return { log, state, deliver };
}

test('a short miss or mute pauses consumers without clearing the picture or inventing samples', () => {
  const { log, state, deliver } = setup();
  deliver(0);
  deliver(60, 0);
  deliver(160, 1, 0, false);
  state.check(350);
  deliver(400);
  state.pause();
  state.check(1050);
  deliver(1100);
  assert.deepEqual(log, [0, 'miss', 400, 'miss', 1100]);
});

test('fresh but slow inference does not flash a signal warning between results', () => {
  const { log, state, deliver } = setup();
  for (let i = 0; i < 8; i++) {
    const time = i * 250;
    deliver(time, 1, 210);
    assert.equal(state.check(time + 210), 140);
    state.check(time + 350);
    assert.deepEqual(log.splice(0), [time, 'expired']);
  }
});

test('frames skipped by a busy worker prove the camera is live but stale results cannot drive the face', () => {
  const { log, state, deliver } = setup();
  deliver(0);
  for (let time = 100; time <= 2100; time += 100) {
    state.frame(time);
    if (time % 400 === 0) state.result({ time: time - 350, face: true, count: 1 }, time);
    state.check(time);
  }
  deliver(2200);
  assert.deepEqual(log, [0, 'miss', 'slow', 2200]);
});

test('a real outage reports only once even if it follows lost face results, then recovers', () => {
  const { log, state, deliver } = setup();
  deliver(0);
  for (let t = 100; t <= 1000; t += 100) deliver(t, 0);
  state.check(2499);
  assert.deepEqual(log, [0, 'miss', 'face']);
  state.check(2500);
  state.check(4000);
  state.frame(4200);
  state.check(4210);
  deliver(4300);
  assert.deepEqual(log, [0, 'miss', 'face', 'signal', 4300]);
});

test('multiple faces immediately stop tracking without waiting out the grace period', () => {
  const { log, deliver } = setup();
  deliver(0);
  deliver(30, 2);
  deliver(60, 2);
  deliver(90);
  assert.deepEqual(log, [0, 'miss', 'multiple', 90]);
});
