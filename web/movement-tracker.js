// Input is a small mirrored RGBA thumbnail. Tracks live only in preview space.
const maxRegions = 4;
const maxGap = 350;

function match(region, tracks, time) {
  let best;
  let bestCost = Infinity;
  for (const track of tracks) {
    if (track.used || time - track.time > maxGap) continue;
    const distance = Math.hypot(region.x - track.x, region.y - track.y);
    const overlapX = Math.min(region.right, track.right) - Math.max(region.left, track.left);
    const overlapY = Math.min(region.bottom, track.bottom) - Math.max(region.top, track.top);
    const intersection = Math.max(0, overlapX) * Math.max(0, overlapY);
    const overlap = intersection / (region.area + track.area - intersection);
    if (distance > .16 && overlap < .12) continue;
    const cost = distance - overlap * .1;
    if (cost < bestCost) {
      best = track;
      bestCost = cost;
    }
  }
  if (!best) return;
  best.used = true;
  region.id = best.id;
  region.dx = region.x - best.x;
  region.dy = region.y - best.y;
}

export function createTracker(width, height) {
  const size = width * height;
  const previous = new Uint8Array(size);
  const difference = new Int16Array(size);
  const histogram = new Uint32Array(511);
  // A blank border means a connected component can never wrap to the next row.
  const stride = width + 2;
  const mask = new Uint8Array(stride * (height + 2));
  const stack = new Uint32Array(size);
  const neighbors = [-stride - 1, -stride, -stride + 1, -1, 1, stride - 1, stride, stride + 1];
  const minPixels = Math.max(6, Math.round(size * .001));
  let lastTime = -Infinity;
  let tracks = [];
  let nextId = 1;

  function updateMask(pixels, threshold) {
    histogram.fill(0);
    for (let i = 0; i < size; i++) {
      const p = i * 4;
      const luma = (54 * pixels[p] + 183 * pixels[p + 1] + 19 * pixels[p + 2]) >> 8;
      difference[i] = luma - previous[i];
      previous[i] = luma;
      histogram[difference[i] + 255]++;
    }
    // Subtract the median shift to suppress a camera auto-exposure step.
    let median = 0;
    let remaining = Math.ceil(size / 2);
    while (remaining > histogram[median]) remaining -= histogram[median++];
    const shift = median - 255;
    let changed = 0;
    for (let y = 0; y < height; y++) {
      const offset = (y + 1) * stride + 1;
      for (let x = 0; x < width; x++) {
        const active = Math.abs(difference[y * width + x] - shift) >= threshold;
        mask[offset + x] = active;
        if (active) changed++;
      }
    }
    return changed;
  }

  function collect(seed, regions, time) {
    let left = width, top = height, right = 0, bottom = 0;
    let totalX = 0, totalY = 0, count = 0;
    let pending = 1;
    stack[0] = seed;
    mask[seed] = 0;
    while (pending) {
      const index = stack[--pending];
      const x = index % stride - 1;
      const y = Math.floor(index / stride) - 1;
      left = Math.min(left, x);
      top = Math.min(top, y);
      right = Math.max(right, x + 1);
      bottom = Math.max(bottom, y + 1);
      totalX += x + .5;
      totalY += y + .5;
      count++;
      for (const delta of neighbors) {
        const next = index + delta;
        if (mask[next]) {
          mask[next] = 0;
          stack[pending++] = next;
        }
      }
    }
    if (count < minPixels || (regions.length === maxRegions && count <= regions.at(-1).count)) return;
    const w = right - left, h = bottom - top;
    const shape = w / h;
    // Shape is a framing hint only. Actual joints come from Pose Landmarker.
    const bodyCandidate = h >= height * .28 && shape >= .18 && shape <= .72 && count > w * h * .18;
    const clipped = left === 0 || right === width || top === 0 || bottom === height;
    regions.push({
      x: totalX / count / width, y: totalY / count / height, dx: 0, dy: 0,
      left: left / width, top: top / height, right: right / width, bottom: bottom / height,
      area: w * h / size, count, bodyCandidate, clipped, time,
    });
    regions.sort((a, b) => b.count - a.count);
    if (regions.length > maxRegions) regions.pop();
  }

  return function track(pixels, time, sensitivity) {
    const changed = updateMask(pixels, Math.round(48 - .4 * sensitivity));
    const reset = time - lastTime > maxGap || time <= lastTime;
    lastTime = time;
    if (reset || changed > size * .55) {
      tracks = [];
      return { time, regions: [], ratio: 0 };
    }
    const regions = [];
    let active = 0;
    if (changed >= minPixels) {
      for (let i = stride + 1; i < mask.length - stride; i++) {
        if (mask[i]) collect(i, regions, time);
      }
      for (const region of regions) {
        match(region, tracks, time);
        region.id ??= nextId++;
        active += region.count;
      }
    }
    // Hold IDs through brief pauses without rendering old coordinates.
    tracks = regions.concat(tracks.filter(t => !t.used && time - t.time <= maxGap)).slice(0, maxRegions);
    return { time, regions, ratio: active / size };
  };
}
