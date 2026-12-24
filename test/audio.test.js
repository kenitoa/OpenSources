import assert from 'node:assert/strict';
import test from 'node:test';
import { createMicrophone } from '../web/audio.js';
import { filterWav, makeWav } from '../web/audio-wave.js';

const rate = 16000;

test('the meter runs without recording and flushes the final partial block in order', async () => {
  let Processor;
  globalThis.sampleRate = rate;
  globalThis.currentFrame = 0;
  globalThis.registerProcessor = (_, type) => { Processor = type; };
  globalThis.AudioWorkletProcessor = class { port = {}; };
  await import('../web/audio-worklet.js');
  const meter = new Processor();
  const replies = [];
  meter.port.postMessage = (message, transfer) => replies.push(structuredClone(message, { transfer }));
  const send = type => meter.port.onmessage({ data: { type } });
  const feed = frames => {
    meter.process([[new Float32Array(frames)]]);
    globalThis.currentFrame += frames;
  };
  feed(640);
  assert.equal(replies.length, 1);
  const level = replies.shift();
  assert.equal(level.type, 'meter');
  assert.equal(level.time, .02);
  assert.equal(level.db, -120);
  assert.equal(level.speech, false);
  send('read');
  send('record');
  feed(4100);
  send('stop');
  const blocks = replies.filter(item => item.type === 'pcm');
  assert.deepEqual(blocks.map(item => item.pcm.length), [4000, 100]);
  assert.deepEqual(replies.at(-1), { type: 'done', frames: 4100, dropped: 0 });
  assert.equal(replies.filter(item => item.type === 'meter').length, 2);

  replies.length = 0;
  send('record');
  feed(60 * rate + 128);
  assert.equal(replies.filter(item => item.type === 'pcm').length, 4);
  assert.deepEqual(replies.at(-1), { type: 'done', frames: 60 * rate, dropped: 236 });
});

test('WAV conversion keeps sample count across block boundaries and leaves the original intact', async () => {
  const pcm = new Int16Array(32770).fill(1234);
  const wav = makeWav([pcm], pcm.length, rate);
  const header = new DataView(await wav.slice(0, 44).arrayBuffer());
  assert.equal(header.getUint32(4, true), wav.size - 8);
  assert.equal(header.getUint16(22, true), 1);
  assert.equal(header.getUint32(24, true), rate);
  assert.equal(header.getUint32(40, true), 2 * pcm.length);
  for (const preset of ['normal', 'gentle']) {
    const { blob } = await filterWav(wav, rate, preset);
    assert.equal(blob.size, wav.size);
    const tail = new Int16Array(await blob.slice(-4).arrayBuffer());
    assert.deepEqual([...tail], [0, 0]);
  }
  assert.equal(new Int16Array(await wav.slice(-2).arrayBuffer())[0], 1234);
});

test('a late microphone grant is released and a closing session drains before finalizing', async () => {
  const states = [], results = [], commands = [];
  let released = 0;
  const stream = {
    getTracks: () => [{ stop() { released++; } }],
    getAudioTracks: () => [{ getSettings: () => ({ deviceId: 'mic' }) }],
  };
  const grant = Promise.withResolvers();
  const mediaDevices = { getUserMedia: () => grant.promise };
  Object.defineProperty(globalThis.navigator, 'mediaDevices', { value: mediaDevices, configurable: true });
  globalThis.window = globalThis;
  globalThis.AudioContext = class {
    sampleRate = rate;
    audioWorklet = { addModule() {} };
    async resume() {}
    async close() {}
    createMediaStreamSource() { return { connect() {}, disconnect() {} }; }
  };
  const port = { postMessage(data) { commands.push(data.type); }, close() {} };
  globalThis.AudioWorkletNode = class {
    port = port;
    disconnect() {}
  };
  const mic = createMicrophone({
    onState: state => states.push(state),
    onSample() {},
    onRecording: (blob, stats) => results.push({ blob, stats }),
  });
  const starting = mic.start();
  await mic.stop();
  grant.resolve(stream);
  assert.equal(await starting, false);
  assert.equal(released, 1);
  assert.deepEqual(states, ['pending', 'off']);

  assert.equal(await mic.start(), true);
  assert.equal(mic.startRecording(), true);
  assert.equal(mic.startRecording(), false);
  const stopping = mic.stop();
  assert.equal(released, 2);
  assert.equal(results.length, 0);
  port.onmessage({ data: { type: 'pcm', pcm: new Int16Array(320) } });
  port.onmessage({ data: { type: 'done', frames: 320, dropped: 0 } });
  await stopping;
  assert.equal(results.length, 1);
  assert.equal(results[0].blob.size, 44 + 320 * 2);
  assert.equal(results[0].stats.flushComplete, true);
  assert.equal(results[0].stats.duration, .02);
  assert.deepEqual(commands, ['threshold', 'record', 'stop', 'written']);
});
