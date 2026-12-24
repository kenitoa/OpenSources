import assert from 'node:assert/strict';
import test from 'node:test';
import { createPatterns, labels } from '../web/patterns.js';

function face(smile = 0, jaw = 0, left = 0, right = 0) {
  const scores = new Float32Array(52);
  scores[44] = scores[45] = smile;
  scores[25] = jaw;
  scores[9] = left;
  scores[10] = right;
  return scores;
}

test('a steady smile survives score noise and jaw motion', () => {
  for (const [a, b] of [
    [face(.35), face(.37)],
    [face(.42, .29), face(.42, .31)],
    [face(.7, .2), face(.7, .4)],
  ]) {
    const patterns = createPatterns();
    for (let i = 0; i < 20; i++) {
      patterns.update(i % 2 ? a : b, i * 33);
      if (i >= 2) assert.equal(patterns.state.expression, '미소');
    }
  }
});

test('a sustained open smile has separate jaw opening and closing thresholds', () => {
  const patterns = createPatterns();
  for (const time of [0, 80]) patterns.update(face(.7, .5), time);
  assert.equal(patterns.state.expression, '입을 벌린 미소');
  for (const time of [160, 240]) patterns.update(face(.7, .29), time);
  assert.equal(patterns.state.expression, '입을 벌린 미소');
  for (const time of [320, 400]) patterns.update(face(.7, .15), time);
  assert.equal(patterns.state.expression, '미소');
});

test('asynchronous eyelids do not turn a one-frame blink into a wink', () => {
  for (const edge of [face(.7, 0, .9, .1), face(.7, 0, .1, .9)]) {
    const patterns = createPatterns();
    for (const time of [0, 80]) patterns.update(face(.7), time);
    patterns.update(edge, 113);
    assert.equal(patterns.state.expression, '미소');
    patterns.update(face(.7, 0, .9, .9), 146);
    assert.equal(patterns.state.expression, '눈 감기·미소');
    patterns.update(edge, 179);
    assert.equal(patterns.state.expression, '눈 감기·미소');
    patterns.update(face(.7), 212);
    patterns.update(face(.7), 400);
    assert.equal(patterns.state.expression, '미소');
  }
});

test('a sustained wink preserves its side and the simultaneous smile', () => {
  for (const [scores, expected] of [
    [face(.7, .5, .9, .1), '왼윙크·미소'],
    [face(.7, .5, .1, .9), '오른윙크·미소'],
  ]) {
    const patterns = createPatterns();
    for (const time of [0, 33, 66, 120, 300]) patterns.update(scores, time);
    assert.equal(patterns.state.expression, expected);
  }
});

test('ineligible frames clear matches and cannot contribute to the next comparison', () => {
  const patterns = createPatterns();
  const neutral = face();
  const smile = face(.7);
  let time = 0;
  for (const i of [0, 0, 1, 1]) {
    assert.ok(patterns.start(labels[i]));
    for (let j = 0; j <= 10; j++) patterns.update(i ? smile : neutral, time += 100);
  }
  for (let i = 0; i < 3; i++) patterns.update(smile, time += 100);
  assert.equal(patterns.state.match, labels[1]);
  for (let i = 0; i < 4; i++) {
    patterns.update(smile, time += 100, false);
    assert.equal(patterns.state.match, '');
    assert.equal(patterns.state.expression, '미소');
  }
  patterns.update(smile, time += 100, true);
  assert.equal(patterns.state.match, '');
  patterns.update(smile, time += 200, true);
  assert.equal(patterns.state.match, labels[1]);
});
