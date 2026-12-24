// A late inference is not a camera outage. Only delivered video frames
// establish signal health, including those skipped while the worker is busy.
const sampleLifetime = 350;
const faceGrace = 750;
const signalGrace = 1500;

export function createTrackingState(events, start) {
  let lastFrame = start;
  let lastResult = start;
  let lastFace = start;
  let validUntil = Infinity;
  let notice = '';

  function frame(now) {
    // After an actual outage give the worker a fresh chance to return.
    if (now - lastFrame >= signalGrace) lastResult = now;
    lastFrame = now;
  }

  function pause(missed = true) {
    if (validUntil === Infinity) return;
    validUntil = Infinity;
    events.pause(missed);
  }

  function show(reason) {
    pause();
    if (notice === reason) return;
    notice = reason;
    events.lost(reason);
  }

  function result(data, now) {
    if (now - data.time >= sampleLifetime) return pause();
    lastResult = now;
    if (data.count > 1) return show('multiple');
    if (!data.face) {
      // Keep the last drawing, never replay the sample or extend its validity.
      pause();
      if (now - lastFace >= faceGrace) show('face');
      return;
    }
    lastFace = now;
    validUntil = data.time + sampleLifetime;
    notice = '';
    events.sample(data);
    return validUntil;
  }

  function check(now) {
    // Expiry invalidates the public frame, but the next capture may already
    // be in the worker. Use its timestamp to decide training continuity.
    if (now >= validUntil) pause(false);
    if (now - lastFrame >= signalGrace) show('signal');
    else if (now - lastResult >= signalGrace && now - lastFrame < sampleLifetime) {
      show('slow');
    }
    // One watchdog per stream, without allocating a timer for each result.
    return Math.max(1, Math.ceil(Math.min(250, validUntil - now)));
  }

  return { frame, result, pause, check };
}
