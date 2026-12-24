import { filterWav } from './audio-wave.js';

self.onmessage = async ({ data }) => {
  try {
    self.postMessage(await filterWav(data.wav, data.rate, data.preset));
  } catch {
    self.postMessage({ error: true });
  }
};
