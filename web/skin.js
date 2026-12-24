// Source coordinates in avatar.webp. The two cutouts share a single decode.
// The head is articulated about the neck. Features use head-local coordinates
// with x = 0 at the nose and y measured from the top of the head.
const radians = Math.PI / 180;
const lashes = '#26172f';
const rest = new Float32Array(52);
const clamp = (value, limit) => Math.max(-limit, Math.min(limit, value));

function oval(ctx, x, y, rx, ry, fill) {
  ctx.beginPath();
  ctx.ellipse(x, y, rx, ry, 0, 0, Math.PI * 2);
  ctx.fillStyle = fill;
  ctx.fill();
}

function stroke(ctx, color, width) {
  ctx.strokeStyle = color;
  ctx.lineWidth = width;
  ctx.stroke();
}

function fill(ctx, color) {
  ctx.fillStyle = color;
  ctx.fill();
}

// Paint the iris only once, then move it behind the animated eyelids.
function createIris() {
  const canvas = new OffscreenCanvas(96, 112);
  const ctx = canvas.getContext('2d');
  ctx.translate(48, 56);
  const iris = ctx.createLinearGradient(0, -42, 0, 48);
  iris.addColorStop(0, '#160f27');
  iris.addColorStop(.38, '#462665');
  iris.addColorStop(.64, '#9355d2');
  iris.addColorStop(.87, '#d6a1ff');
  iris.addColorStop(1, '#9d72e6');
  oval(ctx, 0, 0, 42, 52, '#291935');
  oval(ctx, 0, 0, 38, 48, iris);
  for (let i = -6; i <= 6; i++) {
    const a = i * .22;
    ctx.beginPath();
    ctx.moveTo(21 * Math.sin(a), 29 * Math.cos(a));
    ctx.lineTo(32 * Math.sin(a), 43 * Math.cos(a));
    stroke(ctx, '#fff1ff40', i % 2 ? 2 : 3.5);
  }
  oval(ctx, 0, -4, 20, 32, '#392051');
  oval(ctx, 0, -7, 16, 28, '#1d122e');
  oval(ctx, 0, 20, 9, 5, '#995be7');
  oval(ctx, -23, -1, 11, 15, '#9967da55');
  oval(ctx, -20, -12, 9.5, 8, '#fffaff');
  oval(ctx, -8, -20, 3.2, 3.2, '#fff');
  oval(ctx, 13, 34, 6, 2.8, '#ffe3ff');
  oval(ctx, -25, 22, 3, 3, '#ffdcff');
  ctx.fillStyle = '#fffaff';
  ctx.fill(new Path2D('M24 4 Q25 13 32 14 Q25 15 24 24 Q23 15 16 14 Q23 13 24 4'));
  return canvas;
}

function drawEye(ctx, iris, s, index, side, yaw, pitch, gazeX, gazeY) {
  // Fully close the drawing at a confirmed blink, even when the model
  // retains some lid separation on the far side of a turned head.
  const closed = Math.min(1, Math.max(0, (s[9 + index] - .06) / .56));
  const smile = s[44 + index];
  const open = (1 - closed) * (1 + .22 * s[21 + index] - .2 * s[19 + index] - .09 * smile);
  const lift = 27 * s[3] + 15 * s[4 + index] - 18 * s[1 + index];
  const edge = -8 * open - 7 * smile;
  const seam = (1 - open) * (15 - 33 * smile);
  const top = seam - 46 * open;
  const bottom = seam + 36 * open;
  ctx.save();
  ctx.translate(104 * side + 64 * yaw, 539 + pitch * 65 + side * yaw * pitch * 14);
  ctx.scale(side * (1 - .15 * side * yaw - .15 * yaw * yaw), 1);

  // The inner and outer brow endpoints follow different muscles.
  ctx.beginPath();
  ctx.moveTo(-58, -72 - lift);
  ctx.bezierCurveTo(-43, -83 - lift, 4, -92 - lift * .55, 43, -65 - 22 * s[4 + index]);
  ctx.bezierCurveTo(3, -84 - lift * .55, -21, -78 - lift, -51, -66 - lift);
  ctx.quadraticCurveTo(-63, -63 - lift, -58, -72 - lift);
  fill(ctx, '#392335');

  // One shared seam closes completely. No iris or white remains at a wink.
  if (open > .025) {
    ctx.save();
    ctx.beginPath();
    ctx.moveTo(-55, 6);
    ctx.bezierCurveTo(-37, top, 21, top, 58, edge);
    ctx.bezierCurveTo(40, bottom, -19, bottom, -55, 6);
    const white = ctx.createLinearGradient(0, -32, 0, 20);
    white.addColorStop(0, '#c3b1cd');
    white.addColorStop(.5, '#fff5fa');
    white.addColorStop(1, '#fffcfa');
    fill(ctx, white);
    ctx.clip();
    ctx.scale(side, 1);
    ctx.drawImage(iris, -39 - side * 4 + gazeX * 21, -49 + gazeY * 16, 78, 87);
    ctx.restore();
    ctx.beginPath();
    ctx.moveTo(58, edge);
    ctx.bezierCurveTo(45, bottom * .78, 27, bottom * .84, -4, bottom * .79);
    stroke(ctx, '#714154', 2.8);
  }

  ctx.beginPath();
  ctx.moveTo(-56, 8);
  ctx.bezierCurveTo(-39, top - 8, 16, top - 16, 58, edge - 7);
  ctx.quadraticCurveTo(67, edge - 7, 76, edge - 17);
  ctx.quadraticCurveTo(73, edge - 6, 64, edge - 1);
  ctx.lineTo(74, edge - 2);
  ctx.quadraticCurveTo(66, edge + 5, 56, edge + 5);
  ctx.bezierCurveTo(24, top, -31, top, -56, 8);
  fill(ctx, lashes);
  ctx.beginPath();
  ctx.moveTo(40, edge - 12 * open - 6);
  ctx.quadraticCurveTo(51, edge - 12, 56, edge - 24);
  ctx.quadraticCurveTo(56, edge - 10, 49, edge - 6);
  fill(ctx, lashes);
  ctx.beginPath();
  ctx.moveTo(-42, top * .62 - 12);
  ctx.quadraticCurveTo(-13, top - 24, 30, top * .83 - 12);
  stroke(ctx, '#a55b7180', 2.2);
  ctx.beginPath();
  ctx.moveTo(2, 39 - 7 * smile);
  ctx.quadraticCurveTo(25, 39 - 7 * smile, 37, 31 - 7 * smile);
  stroke(ctx, '#ed969682', 2.3);
  ctx.restore();
}

function drawMouth(ctx, s, yaw, pitch) {
  const jaw = Math.min(1, s[25] * 1.32);
  const purse = Math.max(s[38], s[32]);
  const smile = (s[44] + s[45]) / 2;
  const width = (51 + smile * 22 - purse * 24 + jaw * 6) * (1 - .18 * yaw * yaw);
  const height = Math.max(0, jaw - .065) * 74 + s[32] * 17;
  const left = -4 - s[44] * 26 + s[30] * 21;
  const right = -4 - s[45] * 26 + s[31] * 21;
  const upper = -height * .28;
  const lower = height * .72;
  ctx.save();
  ctx.translate(68 * yaw + 24 * (s[39] - s[33]), 682 + pitch * 53 + 9 * jaw);
  ctx.beginPath();
  ctx.moveTo(-width, left);
  ctx.bezierCurveTo(-width * .57, upper + 2, width * .57, upper + 2, width, right);
  if (height > 1) {
    ctx.bezierCurveTo(width * .55, lower + 2, -width * .55, lower + 2, -width, left);
    fill(ctx, '#661f3d');
    stroke(ctx, '#79334a', 4);
    ctx.clip();
    oval(ctx, 0, lower * .95, width * .81, height * .52, '#dc6682');
    oval(ctx, -6, lower, width * .6, height * .47, '#f68e9f');
    if (smile > .12 || height > 22) {
      ctx.beginPath();
      ctx.moveTo(-width, -46);
      ctx.lineTo(width, -46);
      ctx.lineTo(width, right);
      ctx.bezierCurveTo(width * .48, upper + 14, -width * .48, upper + 14, -width, left);
      fill(ctx, '#fff6f6');
    }
  } else {
    stroke(ctx, '#bd61716b', 8);
    stroke(ctx, '#853849', 3.8);
    oval(ctx, 0, 14, 11, 2.6, '#fffafa');
  }
  ctx.restore();
}

function drawFeatures(ctx, iris, s, yaw, pitch) {
  // Keep the face behind the fringe at the outer limits of head motion.
  ctx.save();
  ctx.clip(faceWindow);
  const gazeX = clamp((s[13] + s[16] - s[15] - s[14]) * .85, 1);
  const gazeY = clamp((s[11] + s[12] - s[17] - s[18]) * .85, 1);
  for (let i = 0; i < 2; i++) {
    const side = i ? 1 : -1;
    const x = side * 132 + yaw * 47;
    const y = 603 + pitch * 55 - s[44 + i] * 10;
    ctx.save();
    ctx.translate(x, y);
    ctx.scale(1, .58);
    const blush = ctx.createRadialGradient(0, 0, 0, 0, 0, 71);
    blush.addColorStop(0, '#f4808f66');
    blush.addColorStop(1, '#f4808f00');
    oval(ctx, 0, 0, 72, 72, blush);
    ctx.restore();
    drawEye(ctx, iris, s, i, side, yaw, pitch, gazeX, gazeY);
  }
  ctx.save();
  ctx.translate(96 * yaw, 624 + 66 * pitch);
  oval(ctx, 0, 0, 9, 5, '#f5a4a566');
  ctx.beginPath();
  ctx.moveTo(3, -8);
  ctx.quadraticCurveTo(-6, -1, -2, 2);
  stroke(ctx, '#c57d7e', 3);
  oval(ctx, 0, -12, 3, 2, '#fff');
  ctx.restore();
  drawMouth(ctx, s, yaw, pitch);
  ctx.restore();
}

const faceWindow = new Path2D('M-205 516 Q-80 466 -76 277 H76 Q89 476 205 516 L164 608 L125 722 L0 799 L-125 722 L-164 608 Z');

export function createSkin(redraw, onFailure) {
  const parts = new Image();
  let iris;
  parts.onload = () => {
    iris = createIris();
    redraw();
  };
  parts.onerror = onFailure;
  parts.src = 'avatar.webp';

  return function render(ctx, pose, scores) {
    if (!iris) return false;
    const { width, height } = ctx.canvas;
    const scale = Math.min(width / 1050, height / 1150);
    const yaw = pose ? -Math.sin(clamp(pose.rotation[1], 45) * radians) : 0;
    const pitch = pose ? Math.sin(clamp(pose.rotation[0], 35) * radians) : 0;
    const roll = pose ? clamp(pose.rotation[2], 32) * radians * .76 : 0;
    ctx.save();
    ctx.globalAlpha = 1;
    ctx.lineCap = ctx.lineJoin = 'round';
    // Anchor the shoulders to the preview, independent of camera translation.
    ctx.translate(width / 2, height - 1150 * scale);
    ctx.scale(scale, scale);
    // The bust follows a fraction of the head turn. Keep the neck anchored.
    ctx.save();
    ctx.translate(0, 742);
    ctx.rotate(roll * .12);
    ctx.fillStyle = '#c8909c';
    ctx.fillRect(-99, -100, 198, 115);
    ctx.drawImage(parts, 874, 150, 900, 706, -566, -8, 1125, 882.5);
    ctx.restore();
    ctx.translate(yaw * 56, 650 + pitch * 22);
    ctx.rotate(roll);
    ctx.translate(0, -620);
    ctx.drawImage(parts, 0, 0, 872, 820, -438, 0, 872, 820);
    drawFeatures(ctx, iris, scores || rest, yaw, pitch);
    ctx.restore();
    return true;
  };
}
