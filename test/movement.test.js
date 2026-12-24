import assert from 'node:assert/strict';
import test from 'node:test';
import { createTracker } from '../web/movement-tracker.js';

const width = 64, height = 36;

function image(background = 0) {
  return new Uint8Array(width * height * 4).fill(background);
}

function block(pixels, x, y, w, h, value = 200) {
  for (let row = y; row < y + h; row++) {
    const start = (row * width + x) * 4;
    pixels.fill(value, start, start + w * 4);
  }
}

test('motion suppresses global exposure steps and ignores isolated pixels', () => {
  const track = createTracker(width, height);
  const lit = image(120);
  assert.equal(track(image(), 0, 100).ratio, 0);
  block(lit, 0, 0, 1, 1);
  assert.equal(track(lit, 100, 100).ratio, 0);
  block(lit, 10, 6, 8, 12, 170);
  const result = track(lit, 200, 100);
  assert.equal(result.ratio, 96 / (width * height));
  assert.equal(result.regions.length, 1);
  assert.equal(result.regions[0].bodyCandidate, true);
  assert.equal(result.regions[0].x, 14 / width);
  assert.equal(result.regions[0].y, 12 / height);
});

test('edge regions do not join across rows and only the four largest survive', () => {
  const track = createTracker(width, height);
  track(image(), 0, 50);
  const next = image();
  block(next, 0, 2, 4, 10);
  block(next, width - 5, 2, 5, 10);
  for (let x = 0; x < 4; x++) block(next, 2 + x * 12, 17, 4 + x, 5);
  const regions = track(next, 100, 50).regions;
  assert.deepEqual(regions.map(region => region.count), [50, 40, 35, 30]);
  assert.equal(regions.filter(region => region.clipped).length, 2);
  assert.equal(new Set(regions.map(region => region.id)).size, 4);
});

test('nearby changes keep their ID across a brief pause and reset on a long gap', () => {
  const track = createTracker(width, height);
  const pixels = image();
  track(pixels, 0, 50);
  block(pixels, 10, 5, 3, 3);
  const first = track(pixels, 100, 50).regions[0];
  assert.equal(first.bodyCandidate, false);
  assert.equal(track(pixels, 200, 50).regions.length, 0);
  block(pixels, 13, 5, 3, 3);
  const next = track(pixels, 300, 50).regions[0];
  assert.equal(first.id, next.id);
  assert.equal(next.dx, 3 / width);
  assert.equal(next.dy, 0);
  assert.equal(track(image(), 700, 50).regions.length, 0);
  assert.notEqual(track(pixels, 800, 50).regions[0].id, next.id);
});

test('higher sensitivity admits a low-contrast change', () => {
  const track = createTracker(width, height);
  track(image(), 0, 50);
  const lowContrast = image();
  block(lowContrast, 14, 14, 5, 5, 22);
  assert.equal(track(lowContrast, 100, 1).ratio, 0);
  assert.ok(track(image(), 200, 100).ratio > 0);
});
