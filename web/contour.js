import { guidePoints } from './guide-points.js';
import { createSkin } from './skin.js';

// MediaPipe topology. Left and right refer to the person facing the camera.
const outline = [10,338,297,332,284,251,389,356,454,323,361,288,397,365,379,378,400,377,152,148,176,149,150,136,172,58,132,93,234,127,162,21,54,103,67,109,10];
const leftEye = [362,398,384,385,386,387,388,466,263,249,390,373,374,380,381,382,362];
const rightEye = [33,246,161,160,159,158,157,173,133,155,154,153,145,144,163,7,33];
const leftBrow = [276,283,282,295,285,336,296,334,293,300,276];
const rightBrow = [46,53,52,65,55,107,66,105,63,70,46];
const lips = [61,185,40,39,37,0,267,269,270,409,291,375,321,405,314,17,84,181,91,146,61];
const mouth = [78,191,80,81,82,13,312,311,310,415,308,324,318,402,317,14,87,178,88,95,78];
const nose = [220,237,238,19,458,457,440];
const nostrils = [209,49,48,64,98,240,60,99,97,2,326,328,290,460,327,294,278,279,429];
const details = [
  [130,25,110,24,23,22,26,112], [359,255,339,254,253,252,256,341],
  [193,122,196,3,51,134], [417,351,419,248,281,363],
  [83,18,313],
];

export function createContour(canvas, onSkinError) {
  const context = canvas.getContext('2d');
  const points = new Float32Array(478 * 2);
  let scores = null;
  let mode = 'guide';
  let pose, renderSkin;
  let skin = false;
  let marker = -1;
  let unit = 1;
  let ink, accent, dots;

  function theme() {
    const style = getComputedStyle(canvas);
    ink = style.color;
    accent = style.getPropertyValue('--accent');
    dots = style.getPropertyValue('--dots');
    draw();
  }

  function path(indices, color, width, opacity = 1) {
    context.beginPath();
    const first = indices[0] * 2;
    const last = indices.length - 1;
    const closed = indices[0] === indices[last];
    const start = closed ? indices[last - 1] * 2 : first;
    context.moveTo((points[start] + points[first]) / 2, (points[start+1] + points[first+1]) / 2);
    for (let n = 0; n < last; n++) {
      const a = indices[n] * 2;
      const b = indices[n+1] * 2;
      context.quadraticCurveTo(points[a], points[a+1],
        (points[a] + points[b]) / 2, (points[a+1] + points[b+1]) / 2);
    }
    if (closed) context.closePath();
    else context.lineTo(points[2*indices[last]], points[2*indices[last]+1]);
    context.strokeStyle = color;
    context.lineWidth = width * unit;
    context.globalAlpha = opacity;
    context.stroke();
  }

  function activity(start, end) {
    let value = 0;
    if (scores) {
      for (let i = start; i <= end; i++) value = Math.max(value, scores[i]);
    }
    return value;
  }

  function feature(indices, strength) {
    path(indices, accent, 2.8 + 2.8 * strength, 0.87 + 0.13 * strength);
  }

  function eye(indices, iris, blink, wide) {
    feature(indices, scores ? Math.max(scores[blink], scores[wide]) : 0);
    context.save();
    context.clip();
    const inside = indices[0] * 2;
    const outside = indices[8] * 2;
    const guide = mode === 'guide';
    const x = guide ? (points[inside] + points[outside]) / 2 : points[2*iris];
    const y = guide ? (points[inside+1] + points[outside+1]) / 2 : points[2*iris+1];
    const radius = guide ? Math.abs(points[inside] - points[outside]) * .18 :
      Math.hypot(points[2*iris+2] - points[2*iris+6], points[2*iris+3] - points[2*iris+7]) / 2;
    context.beginPath();
    context.arc(x, y, radius, 0, 2 * Math.PI);
    context.lineWidth = 2.4 * unit;
    context.stroke();
    context.restore();
  }

  function draw() {
    const { width, height } = canvas;
    context.resetTransform();
    context.clearRect(0, 0, width, height);
    if (!width || !height) return;
    if (skin && renderSkin(context, pose, scores)) return;

    let left = Infinity, top = Infinity, right = -Infinity, bottom = -Infinity;
    for (const i of outline) {
      left = Math.min(left, points[2*i]);
      right = Math.max(right, points[2*i]);
      top = Math.min(top, points[2*i+1]);
      bottom = Math.max(bottom, points[2*i+1]);
    }
    // Fit the tracked face, preserving head rotation and camera aspect ratio.
    const scale = Math.min(width * .88 / (right - left), height * .94 / (bottom - top));
    if (!Number.isFinite(scale)) return;
    unit = (bottom - top) / 950;
    context.translate(width / 2, height / 2);
    context.scale(scale, scale);
    context.translate(-(left + right) / 2, -(top + bottom) / 2);
    context.lineJoin = context.lineCap = 'round';
    wireframe();
    if (marker >= 0 && pose) {
      context.globalAlpha = 1;
      context.fillStyle = '#ffdc88';
      context.strokeStyle = '#352814';
      context.lineWidth = 2 / scale;
      context.beginPath();
      context.arc(points[2 * marker], points[2 * marker + 1], 5 / scale, 0, Math.PI * 2);
      context.fill();
      context.stroke();
    }
  }

  function wireframe() {
    context.fillStyle = dots;
    context.globalAlpha = 1;
    context.beginPath();
    for (let i = 0; i < 468; i++) {
      const x = points[2*i], y = points[2*i+1];
      context.moveTo(x + 2.2 * unit, y);
      context.arc(x, y, 2.2 * unit, 0, Math.PI * 2);
    }
    context.fill();
    for (const line of details) path(line, ink, 1.25, .48);
    path(outline, ink, 3.4 + activity(23, 26));
    path(nose, ink, 2.3, .75);
    feature(nostrils, activity(50, 51));
    feature(leftBrow, scores ? Math.max(scores[1], scores[3], scores[4]) : 0);
    feature(rightBrow, scores ? Math.max(scores[2], scores[3], scores[5]) : 0);
    eye(leftEye, 473, 9, 21);
    eye(rightEye, 468, 10, 22);
    feature(lips, activity(27, 49));
    feature(mouth, activity(25, 27));
  }

  function guide() {
    mode = 'guide';
    pose = null;
    points.set(guidePoints);
    scores = null;
    draw();
  }

  function track(data, trackedPose) {
    mode = 'live';
    scores = data.scores;
    pose = trackedPose;
    const { aspect } = data;
    const xyz = pose?.xyz;
    for (let i = 0; i < 478; i++) {
      points[2*i] = (1 - (xyz ? xyz[3*i] : data.face[2*i])) * aspect;
      points[2*i+1] = xyz ? xyz[3*i+1] : data.face[2*i+1];
    }
    draw();
  }

  new ResizeObserver(([entry]) => {
    const ratio = Math.min(devicePixelRatio, 2);
    canvas.width = Math.round(entry.contentRect.width * ratio);
    canvas.height = Math.round(entry.contentRect.height * ratio);
    draw();
  }).observe(canvas);
  guide();
  theme();
  function preview(enabled, index) {
    skin = enabled;
    marker = index;
    canvas.classList.toggle('character', enabled);
    if (enabled) {
      renderSkin ??= createSkin(draw, () => {
        renderSkin = null;
        preview(false, marker);
        onSkinError();
      });
    }
    draw();
  }

  return { guide, track, theme, preview };
}
