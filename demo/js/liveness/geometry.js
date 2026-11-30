// Geometry helpers for the standard 68-point (iBUG / dlib) landmark layout.
// `lm` is a flat array [x0, y0, x1, y1, ...] of 68 points in raw (un-mirrored)
// frame pixel coordinates.

export const pt = (lm, i) => [lm[i * 2], lm[i * 2 + 1]];
export const dist = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);
const mid = (a, b) => [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];

function eyeAspectRatio(lm, s) {
  // s = first index of the eye (36 = subject's right eye, 42 = left eye)
  const p = (k) => pt(lm, s + k);
  const h = dist(p(0), p(3));
  if (h === 0) return 0;
  return (dist(p(1), p(5)) + dist(p(2), p(4))) / (2 * h);
}

/**
 * Per-frame landmark metrics. All values are normalised by face size.
 *  yawProxy   : nose-tip offset from the jaw midline, in jaw widths.
 *               Positive = nose moved to the image right = subject turned to THEIR left.
 *  pitchProxy : nose-tip distance below the eye line, in outer-eye-corner widths
 *               (independent of the jaw, so opening the mouth does not affect it).
 *               Decreases when looking up, increases when looking down.
 *  ear        : mean eye aspect ratio (drops when eyes close).
 *  mar        : inner-mouth aspect ratio (rises when mouth opens).
 *  perspRatio : inner features (nose wings + inner eye corners) / jaw width.
 *               Grows when a real 3D face comes closer (perspective), constant for a flat photo.
 */
export function faceMetrics(lm, frameW) {
  const jawL = pt(lm, 0);
  const jawR = pt(lm, 16);
  const jawWidth = dist(jawL, jawR) || 1;
  const jawMid = mid(jawL, jawR);
  const nose = pt(lm, 30);
  const eyeMid = mid(mid(pt(lm, 36), pt(lm, 39)), mid(pt(lm, 42), pt(lm, 45)));

  // project the nose offset onto the jaw axis so head roll does not leak into yaw
  const ax = [(jawR[0] - jawL[0]) / jawWidth, (jawR[1] - jawL[1]) / jawWidth];
  const yawProxy = ((nose[0] - jawMid[0]) * ax[0] + (nose[1] - jawMid[1]) * ax[1]) / jawWidth;

  const eyeSpan = dist(pt(lm, 36), pt(lm, 45)) || 1;
  const perp = [-ax[1], ax[0]];
  const pitchProxy = ((nose[0] - eyeMid[0]) * perp[0] + (nose[1] - eyeMid[1]) * perp[1]) / eyeSpan;

  const ear = (eyeAspectRatio(lm, 36) + eyeAspectRatio(lm, 42)) / 2;

  const mouthW = dist(pt(lm, 60), pt(lm, 64)) || 1;
  const mar =
    (dist(pt(lm, 61), pt(lm, 67)) + dist(pt(lm, 62), pt(lm, 66)) + dist(pt(lm, 63), pt(lm, 65))) /
    (3 * mouthW);

  const inner = dist(pt(lm, 31), pt(lm, 35)) + dist(pt(lm, 39), pt(lm, 42));
  const perspRatio = inner / jawWidth;

  const xs = [];
  const ys = [];
  for (let i = 0; i < 68; i++) {
    xs.push(lm[i * 2]);
    ys.push(lm[i * 2 + 1]);
  }
  const cx = (Math.min(...xs) + Math.max(...xs)) / 2;
  const cy = (Math.min(...ys) + Math.max(...ys)) / 2;

  return {
    yawProxy,
    pitchProxy,
    ear,
    mar,
    perspRatio,
    jawWidth,
    widthNorm: frameW ? jawWidth / frameW : 0,
    center: [cx, cy],
  };
}

export function median(arr) {
  if (!arr.length) return NaN;
  const s = [...arr].sort((a, b) => a - b);
  const m = Math.floor(s.length / 2);
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
}

export function pearson(xs, ys) {
  const n = Math.min(xs.length, ys.length);
  if (n < 3) return 0;
  let mx = 0;
  let my = 0;
  for (let i = 0; i < n; i++) {
    mx += xs[i];
    my += ys[i];
  }
  mx /= n;
  my /= n;
  let sxy = 0;
  let sxx = 0;
  let syy = 0;
  for (let i = 0; i < n; i++) {
    const dx = xs[i] - mx;
    const dy = ys[i] - my;
    sxy += dx * dy;
    sxx += dx * dx;
    syy += dy * dy;
  }
  if (sxx === 0 || syy === 0) return 0;
  return sxy / Math.sqrt(sxx * syy);
}

// mean-centred cosine similarity (matches the original SDK's matchFeature)
export function cosineSimilarity(a, b) {
  if (!a || !b || a.length !== b.length || !a.length) return NaN;
  const n = a.length;
  let ma = 0;
  let mb = 0;
  for (let i = 0; i < n; i++) {
    ma += a[i];
    mb += b[i];
  }
  ma /= n;
  mb /= n;
  let d = 0;
  let na = 0;
  let nb = 0;
  for (let i = 0; i < n; i++) {
    const x = a[i] - ma;
    const y = b[i] - mb;
    d += x * y;
    na += x * x;
    nb += y * y;
  }
  if (!na || !nb) return NaN;
  return d / Math.sqrt(na * nb);
}

// ---------------------------------------------------------------- planarity
// Every point of a FLAT surface (photo, screen) maps from one view to another
// by a single homography. A real head does not: the nose sticks out of the
// face plane. We fit a homography on the outline, brows, eyes and mouth, then
// measure how far the nose lands from where a flat surface would put it.

const PLANE_IDX = [
  0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26,
  36, 37, 38, 39, 40, 41, 42, 43, 44, 45, 46, 47, 48, 49, 50, 51, 52, 53, 54, 55, 56, 57, 58, 59,
];
const NOSE_IDX = [28, 29, 30, 31, 32, 33, 34, 35];

function solveLinear(A, b) {
  // Gaussian elimination with partial pivoting (A is n x n)
  const n = b.length;
  const M = A.map((row, i) => [...row, b[i]]);
  for (let c = 0; c < n; c++) {
    let p = c;
    for (let r = c + 1; r < n; r++) if (Math.abs(M[r][c]) > Math.abs(M[p][c])) p = r;
    if (Math.abs(M[p][c]) < 1e-12) return null;
    [M[c], M[p]] = [M[p], M[c]];
    for (let r = 0; r < n; r++) {
      if (r === c) continue;
      const f = M[r][c] / M[c][c];
      for (let k = c; k <= n; k++) M[r][k] -= f * M[c][k];
    }
  }
  return M.map((row, i) => row[n] / row[i]);
}

function normaliser(pts) {
  let mx = 0;
  let my = 0;
  for (const [x, y] of pts) {
    mx += x;
    my += y;
  }
  mx /= pts.length;
  my /= pts.length;
  let d = 0;
  for (const [x, y] of pts) d += Math.hypot(x - mx, y - my);
  const s = Math.SQRT2 / (d / pts.length || 1);
  return { f: ([x, y]) => [(x - mx) * s, (y - my) * s], inv: ([x, y]) => [x / s + mx, y / s + my] };
}

// least-squares homography src -> dst (h33 = 1), with Hartley normalisation
export function fitHomography(src, dst) {
  const ns = normaliser(src);
  const nd = normaliser(dst);
  const AtA = Array.from({ length: 8 }, () => new Array(8).fill(0));
  const Atb = new Array(8).fill(0);
  const add = (row, rhs) => {
    for (let i = 0; i < 8; i++) {
      Atb[i] += row[i] * rhs;
      for (let j = 0; j < 8; j++) AtA[i][j] += row[i] * row[j];
    }
  };
  for (let k = 0; k < src.length; k++) {
    const [x, y] = ns.f(src[k]);
    const [u, v] = nd.f(dst[k]);
    add([x, y, 1, 0, 0, 0, -u * x, -u * y], u);
    add([0, 0, 0, x, y, 1, -v * x, -v * y], v);
  }
  const h = solveLinear(AtA, Atb);
  if (!h) return null;
  return (p) => {
    const [x, y] = ns.f(p);
    const w = h[6] * x + h[7] * y + 1;
    return nd.inv([(h[0] * x + h[1] * y + h[2]) / w, (h[3] * x + h[4] * y + h[5]) / w]);
  };
}

/**
 * How far the nose deviates from a flat-surface explanation of the motion
 * between two landmark sets, in units of the outer-eye-corner distance.
 * ~0 for a photo/screen however it is tilted; large for a real head that turned.
 */
export function planarResidual(baseLm, lm) {
  const P = (L, i) => [L[i * 2], L[i * 2 + 1]];
  const H = fitHomography(
    PLANE_IDX.map((i) => P(baseLm, i)),
    PLANE_IDX.map((i) => P(lm, i))
  );
  if (!H) return NaN;
  const eyeSpan = dist(P(lm, 36), P(lm, 45)) || 1;
  let sum = 0;
  for (const i of NOSE_IDX) sum += dist(H(P(baseLm, i)), P(lm, i));
  return sum / NOSE_IDX.length / eyeSpan;
}
