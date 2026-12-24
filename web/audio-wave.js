// Internal format: mono signed PCM16. The Blob parts can be released as each
// block is written, and the RIFF length is known only once capture drains.
export function makeWav(parts, frames, rate) {
  const buffer = new ArrayBuffer(44);
  const header = new DataView(buffer);
  function tag(offset, value) {
    for (let i = 0; i < value.length; i++) header.setUint8(offset + i, value.charCodeAt(i));
  }
  tag(0, 'RIFF');
  header.setUint32(4, 36 + frames * 2, true);
  tag(8, 'WAVEfmt ');
  header.setUint32(16, 16, true);
  header.setUint16(20, 1, true);
  header.setUint16(22, 1, true);
  header.setUint32(24, rate, true);
  header.setUint32(28, rate * 2, true);
  header.setUint16(32, 2, true);
  header.setUint16(34, 16, true);
  tag(36, 'data');
  header.setUint32(40, frames * 2, true);
  return new Blob([buffer, ...parts], { type: 'audio/wav' });
}

async function* blocks(wav) {
  const bytes = 64 * 1024;
  for (let offset = 44; offset < wav.size; offset += bytes) {
    yield new Int16Array(await wav.slice(offset, offset + bytes).arrayBuffer());
  }
}

// Estimate the quietest fifth of 20 ms windows with a fixed-size histogram.
async function measure(wav, rate) {
  const levels = new Uint32Array(101);
  const size = Math.round(rate / 50);
  let power = 0, peak = 0, windows = 0, count = 0;
  for await (const block of blocks(wav)) {
    for (const sample of block) {
      const value = sample / 32768;
      peak = Math.max(peak, Math.abs(value));
      power += value * value;
      if (++count === size) {
        const db = Math.min(100, Math.round(-10 * Math.log10(power / size)));
        levels[db]++;
        windows++;
        power = count = 0;
      }
    }
  }
  let quiet = 100;
  let remaining = Math.ceil(windows * .2);
  while (quiet > 0 && remaining > levels[quiet]) remaining -= levels[quiet--];
  return { peak, floor: 10 ** (-quiet / 20) };
}

// Process the app's own WAV, preserving the input and filter state across blocks.
export async function filterWav(wav, rate, preset) {
  const gentle = preset === 'gentle';
  const { peak, floor } = await measure(wav, rate);
  const highPass = Math.exp(-2 * Math.PI * (gentle ? 50 : 80) / rate);
  const lowPass = 1 - Math.exp(-2 * Math.PI * (gentle ? 7600 : 6600) / rate);
  const gate = Math.max(.001, Math.min(.025, floor * (gentle ? 1.4 : 2.2)));
  const gain = Math.min(gentle ? 1.6 : 3, .9 / Math.max(.001, peak));
  const release = Math.exp(-1 / (.05 * rate));
  let previous = 0, high = 0, low = 0, envelope = 0;
  let inputPower = 0, outputPower = 0;
  const parts = [];
  for await (const block of blocks(wav)) {
    for (let i = 0; i < block.length; i++) {
      const input = block[i] / 32768;
      inputPower += input * input;
      high = highPass * (high + input - previous);
      previous = input;
      low += lowPass * (high - low);
      envelope = Math.max(Math.abs(low), release * envelope);
      const reduction = (gentle ? .2 : .55) * Math.max(0, 1 - envelope / gate);
      let value = low * (1 - reduction) * gain;
      if (Math.abs(value) > .85) {
        value = Math.sign(value) * (.85 + .15 * Math.tanh((Math.abs(value) - .85) / .15));
      }
      outputPower += value * value;
      block[i] = Math.round(value * 32767);
    }
    parts.push(new Blob([block]));
  }
  return {
    blob: makeWav(parts, (wav.size - 44) / 2, rate),
    suggestedPreset: outputPower < inputPower * .5 ? 'gentle' : preset,
  };
}
