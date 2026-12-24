// Record only on request. Meter messages carry a 40 ms summary, never raw PCM.
class MicrophoneMeter extends AudioWorkletProcessor {
  constructor() {
    super();
    this.windowSize = Math.round(sampleRate / 25);
    this.wave = new Float32Array(64);
    this.threshold = .015;
    this.noise = .001;
    this.voiced = 0;
    this.waiting = 0;
    this.skipped = 0;
    this.clearWindow();
    this.port.onmessage = ({ data }) => {
      switch (data.type) {
        case 'threshold':
          this.threshold = data.value;
          this.noise = .001;
          this.voiced = 0;
          break;
        case 'read':
          this.waiting--;
          break;
        case 'record':
          this.recording = { frames: 0, sent: 0, dropped: 0, offset: 0 };
          break;
        case 'written':
          if (this.recording) this.recording.sent--;
          break;
        case 'stop':
          if (this.recording) this.finish();
          break;
      }
    };
  }

  clearWindow() {
    this.count = this.power = this.peak = this.crossings = this.clipped = this.sign = 0;
    this.wave.fill(0);
  }

  report(end) {
    const rms = Math.sqrt(this.power / this.count);
    const zcr = this.crossings / (this.count - 1);
    const gate = Math.max(this.threshold, Math.min(.04, 2.2 * this.noise));
    if (rms < gate) this.noise += .02 * (rms - this.noise);
    const candidate = rms >= gate && this.peak >= 2 * gate && zcr <= .6;
    this.voiced = candidate ? this.voiced + 1 : 0;
    if (this.waiting < 2) {
      this.waiting++;
      this.port.postMessage({
        type: 'meter', time: (end - this.count / 2) / sampleRate,
        rms, peak: this.peak, db: Math.max(-120, 20 * Math.log10(rms)),
        zcr, clipping: this.clipped / this.count, speech: this.voiced >= 3,
        wave: this.wave, skipped: this.skipped,
        queued: this.recording?.sent || 0, dropped: this.recording?.dropped || 0,
      });
    } else this.skipped++;
    this.clearWindow();
  }

  sendBlock() {
    const rec = this.recording;
    if (!rec.offset) return;
    // Bound the queue if a long UI task prevents the main thread draining it.
    if (rec.sent < 4) {
      const pcm = rec.block.subarray(0, rec.offset);
      this.port.postMessage({ type: 'pcm', pcm }, [pcm.buffer]);
      rec.sent++;
    } else rec.dropped++;
    rec.offset = 0;
  }

  finish() {
    this.sendBlock();
    const { frames, dropped } = this.recording;
    this.recording = null;
    this.port.postMessage({ type: 'done', frames, dropped });
  }

  process(inputs) {
    const samples = inputs[0]?.[0];
    if (!samples) return true;
    for (let i = 0; i < samples.length; i++) {
      const value = Math.min(1, Math.max(-1, samples[i]));
      const magnitude = Math.abs(value);
      const bucket = Math.floor(this.count * this.wave.length / this.windowSize);
      if (magnitude > Math.abs(this.wave[bucket])) this.wave[bucket] = value;
      this.power += value * value;
      this.peak = Math.max(this.peak, magnitude);
      if (magnitude >= .98) this.clipped++;
      if (value !== 0) {
        if (this.sign * value < 0) this.crossings++;
        this.sign = value;
      }
      if (++this.count === this.windowSize) this.report(currentFrame + i + 1);

      const rec = this.recording;
      if (rec) {
        if (!rec.offset) rec.block = new Int16Array(Math.floor(sampleRate / 4));
        rec.block[rec.offset++] = Math.round(value * (value < 0 ? 32768 : 32767));
        if (++rec.frames === sampleRate * 60) this.finish();
        else if (rec.offset === rec.block.length) this.sendBlock();
      }
    }
    return true;
  }
}

registerProcessor('microphone-meter', MicrophoneMeter);
