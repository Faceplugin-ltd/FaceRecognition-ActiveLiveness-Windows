// Face analysis on top of ONNX Runtime Web. No OpenCV, no SDK.
// Pre/post-processing matches the bundled models:
//   fr_detect   Ultra-Light RFB-320   in [1,3,240,320] RGB (v-127)/128  -> scores, boxes (normalised corners)
//   fr_landmark 68-point              in [1,1,64,64]  gray/256 of the face box -> 136 values in 0..1 of the box
//   fr_pose     HopeNet (66 bins)     in [1,3,224,224] RGB ImageNet norm, box padded by 1/4 per side
//   fr_eye      open/closed           in [1,1,24,24]  gray/255; class 0 = closed, class 1 = open

const ort = window.ort;

const MODEL_FILES = {
  detect: "fr_detect.onnx",
  landmark: "fr_landmark.onnx",
  pose: "fr_pose.onnx",
  eye: "fr_eye.onnx",
};

const DETECT_THRESHOLD = 0.7;
const NMS_IOU = 0.4;
function makeCanvas(w, h) {
  const c = document.createElement("canvas");
  c.width = w;
  c.height = h;
  return c;
}

function softmax(arr) {
  let max = -Infinity;
  for (const v of arr) if (v > max) max = v;
  const e = Array.from(arr, (v) => Math.exp(v - max));
  const s = e.reduce((a, b) => a + b, 0);
  return e.map((v) => v / s);
}

function iou(a, b) {
  const ix = Math.max(0, Math.min(a[2], b[2]) - Math.max(a[0], b[0]));
  const iy = Math.max(0, Math.min(a[3], b[3]) - Math.max(a[1], b[1]));
  const inter = ix * iy;
  const u = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter;
  return u > 0 ? inter / u : 0;
}

export class FaceEngine {
  constructor({ modelPath = "models/", wasmPath = "vendor/" } = {}) {
    if (!ort) throw new Error("onnxruntime-web (vendor/ort.min.js) is not loaded");
    this.modelPath = modelPath;
    ort.env.wasm.wasmPaths = wasmPath;
    // threads need cross-origin isolation (COOP/COEP headers); fall back to 1 thread
    // ?threads=1 in the page address forces single-thread mode
    const forced = Number(new URLSearchParams(location.search).get("threads"));
    this.threads = forced > 0 ? forced : self.crossOriginIsolated ? Math.min(4, navigator.hardwareConcurrency || 2) : 1;
    if (!self.crossOriginIsolated) this.threads = 1;
    ort.env.wasm.numThreads = this.threads;
    this.sessions = {};
    this.work = makeCanvas(320, 240);
    this.workCtx = this.work.getContext("2d", { willReadFrequently: true });
  }

  // `skip`: model names not to load. Sessions are created in parallel so the four
  // ONNX downloads and WASM compiles overlap instead of waiting end-to-end.
  async load(onProgress = () => {}, { skip = [] } = {}) {
    const names = Object.keys(MODEL_FILES).filter((n) => !skip.includes(n));
    let done = 0;
    await Promise.all(
      names.map(async (name) => {
        this.sessions[name] = await ort.InferenceSession.create(this.modelPath + MODEL_FILES[name], {
          executionProviders: ["wasm"],
          graphOptimizationLevel: "all",
        });
        done += 1;
        onProgress(done, names.length);
      })
    );
  }

  // ------------------------------------------------------------ pixels -> tensors
  // Draws src[sx,sy,sw,sh] scaled to w x h on the work canvas and returns RGBA data.
  sample(src, sx, sy, sw, sh, w, h) {
    const c = this.work;
    if (c.width !== w || c.height !== h) {
      c.width = w;
      c.height = h;
    }
    const ctx = this.workCtx;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = "medium";
    ctx.drawImage(src, sx, sy, sw, sh, 0, 0, w, h);
    return ctx.getImageData(0, 0, w, h).data;
  }

  static rgbTensor(px, w, h, norm) {
    const n = w * h;
    const out = new Float32Array(3 * n);
    for (let i = 0; i < n; i++) {
      out[i] = norm(px[i * 4], 0);
      out[n + i] = norm(px[i * 4 + 1], 1);
      out[2 * n + i] = norm(px[i * 4 + 2], 2);
    }
    return new ort.Tensor("float32", out, [1, 3, h, w]);
  }

  static grayTensor(px, w, h, div) {
    const n = w * h;
    const out = new Float32Array(n);
    for (let i = 0; i < n; i++) {
      out[i] = (0.299 * px[i * 4] + 0.587 * px[i * 4 + 1] + 0.114 * px[i * 4 + 2]) / div;
    }
    return new ort.Tensor("float32", out, [1, 1, h, w]);
  }

  // ------------------------------------------------------------ models
  async detect(frame) {
    const W = frame.width;
    const H = frame.height;
    const px = this.sample(frame, 0, 0, W, H, 320, 240);
    const input = FaceEngine.rgbTensor(px, 320, 240, (v) => (v - 127) / 128);
    const out = await this.sessions.detect.run({ input });
    const scores = out.scores.data;
    const boxes = out.boxes.data;
    const cands = [];
    for (let i = 0; i < scores.length / 2; i++) {
      const s = scores[i * 2 + 1];
      if (s >= DETECT_THRESHOLD) {
        cands.push({
          s,
          b: [boxes[i * 4] * W, boxes[i * 4 + 1] * H, boxes[i * 4 + 2] * W, boxes[i * 4 + 3] * H],
        });
      }
    }
    cands.sort((a, b) => b.s - a.s);
    const kept = [];
    for (const c of cands) {
      if (kept.every((k) => iou(k.b, c.b) < NMS_IOU)) kept.push(c);
      if (kept.length >= 10) break;
    }
    // square box (side = height), centred, clipped - the crop the landmark model expects
    return kept.map(({ s, b }) => {
      const h = b[3] - b[1];
      const cx = (b[0] + b[2]) / 2;
      return {
        score: s,
        raw: b,
        box: [Math.max(0, cx - h / 2), Math.max(0, b[1]), Math.min(W, cx + h / 2), Math.min(H, b[3])],
      };
    });
  }

  async landmarks(frame, box) {
    const [x1, y1, x2, y2] = box;
    const w = x2 - x1;
    const h = y2 - y1;
    const px = this.sample(frame, x1, y1, w, h, 64, 64);
    const input = FaceEngine.grayTensor(px, 64, 64, 256);
    const out = await this.sessions.landmark.run({ input });
    const d = out.output.data;
    const lm = new Array(136);
    for (let i = 0; i < 68; i++) {
      lm[i * 2] = d[i * 2] * w + x1;
      lm[i * 2 + 1] = d[i * 2 + 1] * h + y1;
    }
    return lm;
  }

  async pose(frame, box) {
    const [x1, y1, x2, y2] = box;
    const w = x2 - x1;
    const h = y2 - y1;
    const cx1 = Math.max(0, x1 - w / 4);
    const cy1 = Math.max(0, y1 - h / 4);
    const cx2 = Math.min(frame.width, x2 + w / 4);
    const cy2 = Math.min(frame.height, y2 + h / 4);
    const px = this.sample(frame, cx1, cy1, cx2 - cx1, cy2 - cy1, 224, 224);
    const mean = [0.485, 0.456, 0.406];
    const std = [0.229, 0.224, 0.225];
    const input = FaceEngine.rgbTensor(px, 224, 224, (v, c) => (v / 255 - mean[c]) / std[c]);
    const out = await this.sessions.pose.run({ input });
    const names = this.sessions.pose.outputNames; // [yaw, pitch, roll]
    const angle = (t) => softmax(t.data).reduce((acc, p, i) => acc + p * i, 0) * 3 - 99;
    return {
      yaw: angle(out[names[0]]),
      pitch: angle(out[names[1]]),
      roll: angle(out[names[2]]),
    };
  }

  // returns { closed: [bool, bool], openProb: [p, p] } (points 36-41 come first)
  async eyes(frame, lm) {
    const res = [];
    const probs = [];
    for (const s of [36, 42]) {
      const p = (k) => [lm[(s + k) * 2], lm[(s + k) * 2 + 1]];
      const cx = (p(1)[0] + p(2)[0] + p(4)[0] + p(5)[0]) / 4;
      const cy = (p(1)[1] + p(2)[1] + p(4)[1] + p(5)[1]) / 4;
      let size = Math.floor((p(3)[0] - p(0)[0]) * 1.6);
      if (size < 4) {
        res.push(false);
        probs.push(null);
        continue;
      }
      const x0 = Math.max(0, cx - size / 2);
      const y0 = Math.max(0, cy - size / 2);
      size = Math.min(size, frame.width - x0 - 1, frame.height - y0 - 1);
      const px = this.sample(frame, x0, y0, size, size, 24, 24);
      const input = FaceEngine.grayTensor(px, 24, 24, 255);
      const out = await this.sessions.eye.run({ input });
      const pr = softmax(out.output.data);
      res.push(pr[0] > pr[1]); // class 0 = closed
      probs.push(pr[1]);
    }
    return { closed: res, openProb: probs };
  }

  /**
   * One observation for LivenessSession.
   * @param {HTMLCanvasElement} frame raw (un-mirrored) frame
   * @param {{pose?:boolean, eyes?:boolean}} needs
   */
  async analyze(frame, needs = {}) {
    const obs = {
      t: performance.now(),
      frameW: frame.width,
      frameH: frame.height,
      faceCount: 0,
      bbox: null,
      landmarks: null,
      yaw: null,
      pitch: null,
      roll: null,
      eyesClosed: null,
      embedding: null,
      embeddingSupported: false, // no face-embedding model is bundled; matching is done on the server
    };
    const faces = await this.detect(frame);
    obs.faceCount = faces.length;
    if (faces.length !== 1) {
      if (faces.length) obs.bbox = faces[0].box;
      return obs;
    }
    const box = faces[0].box;
    obs.bbox = box;
    obs.landmarks = await this.landmarks(frame, box);
    if (needs.pose) Object.assign(obs, await this.pose(frame, box));
    if (needs.eyes) {
      const e = await this.eyes(frame, obs.landmarks);
      obs.eyesClosed = e.closed;
      obs.eyeOpenProb = e.openProb.every((p) => p !== null) ? e.openProb : null;
    }
    return obs;
  }
}
