// Challenge state machines. Each challenge is driven frame by frame:
//   update(obs, m, ctx) -> { status: "running" | "passed" | "failed", reason? }
// obs : raw observation from the detector (timestamps, pose, eye state, ...)
// m   : landmark metrics from geometry.faceMetrics()
// ctx : { baseline, cfg, emit }
//
// Every challenge starts in a "ready" phase: the user must hold a neutral pose
// for a RANDOM delay before the instruction appears. The reaction is then timed
// against the moment the instruction was shown, so a pre-recorded video cannot
// line its movements up with the prompts.

import { planarResidual, median } from "./geometry.js";

const clamp01 = (v) => Math.max(0, Math.min(1, v));
const mean = (a) => a.reduce((x, y) => x + y, 0) / a.length;

class Challenge {
  // `params` are issued by the server (see liveness_session.py). When a value is
  // supplied it is used as-is, so the server decides it; when it is absent the
  // challenge falls back to `rng`, which keeps this module usable on its own in the
  // simulator and tests.
  constructor(type, cfg, rng, params = {}) {
    this.type = type;
    this.cfg = cfg;
    this.params = params || {};
    this.phase = "ready"; // ready -> prompted
    this.promptDelay =
      this.params.promptDelayMs != null
        ? Number(this.params.promptDelayMs)
        : cfg.promptDelayMinMs + rng() * (cfg.promptDelayMaxMs - cfg.promptDelayMinMs);
    this.readySince = null;
    this.badSince = null;
    this.promptAt = null;
    this.moveAt = null;
    this.progress = 0;
    this.metrics = {};
    this.hint = null;
  }

  needs() {
    return { pose: false, eyes: false };
  }

  isNeutral() {
    return true;
  }

  // head roughly where it was at calibration (not turned / tilted)
  poseNeutral(m, b) {
    const n = this.cfg.neutral;
    return Math.abs(m.yawProxy - b.yawProxy) < n.yawProxy && Math.abs(m.pitchProxy - b.pitchProxy) < n.pitchProxy;
  }

  // says WHICH way to correct instead of a generic "look straight"
  poseHint(m, b) {
    const n = this.cfg.neutral;
    const dy = (m.yawProxy - b.yawProxy) / n.yawProxy;
    const dp = (m.pitchProxy - b.pitchProxy) / n.pitchProxy;
    if (Math.max(Math.abs(dy), Math.abs(dp)) < 1) return null;
    // nose towards image right = the user turned to THEIR left
    if (Math.abs(dy) >= Math.abs(dp)) return dy > 0 ? "Turn your head slightly to your right" : "Turn your head slightly to your left";
    return dp > 0 ? "Raise your chin slightly" : "Lower your chin slightly";
  }

  readyHint(obs, m, ctx) {
    return this.poseHint(m, ctx.baseline) || "Hold still";
  }

  // returns null to keep running, or a result object
  markMove(t) {
    if (this.moveAt !== null) return null;
    this.moveAt = t;
    const reaction = t - this.promptAt;
    this.metrics.reactionMs = Math.round(reaction);
    if (reaction < this.cfg.minReactionMs) return { status: "failed", reason: "reaction_too_fast" };
    if (reaction > this.cfg.maxReactionMs) return { status: "failed", reason: "reaction_too_slow" };
    return null;
  }

  update(obs, m, ctx) {
    this.hint = null;
    if (this.phase === "ready") {
      if (this.isNeutral(obs, m, ctx)) {
        this.badSince = null;
        if (this.readySince === null) this.readySince = obs.t;
        this.onReadyFrame(obs, m, ctx);
        if (obs.t - this.readySince >= this.promptDelay && this.canPrompt(obs, m, ctx)) {
          this.phase = "prompted";
          this.promptAt = obs.t;
        }
      } else {
        // ignore short glitches (one noisy frame, a natural blink); only a
        // sustained problem restarts the wait and shows the hint
        if (this.badSince === null) this.badSince = obs.t;
        if (obs.t - this.badSince >= this.cfg.readyGraceMs) {
          this.readySince = null;
          this.hint = this.readyHint(obs, m, ctx);
        }
      }
      return { status: "running" };
    }
    if (this.moveAt === null && obs.t - this.promptAt > this.cfg.maxReactionMs) {
      return { status: "failed", reason: "no_reaction" };
    }
    const odd = this.unexpectedMovement(obs, m, ctx.baseline);
    if (odd) return { status: "failed", reason: "unexpected_movement", detail: odd };
    return this.respond(obs, m, ctx) || { status: "running" };
  }

  // A scripted / replayed video tends to perform the WRONG action while waiting
  // for the right one. Real users rarely do. Blinks are natural and ignored.
  unexpectedMovement(obs, m, b) {
    const u = this.cfg.unexpected;
    const t = this.type;
    // the circle moves the head in every direction, so only the mouth is checked
    const isTurn = t === "turnLeft" || t === "turnRight" || t === "circle";
    const isLook = t === "lookUp" || t === "lookDown" || t === "circle";
    if (!isTurn && Math.abs(m.yawProxy - b.yawProxy) > u.yawProxy) return "head_turn";
    // leaning in naturally tilts the head, so tilt is allowed while moving closer
    if (!isLook && !isTurn && t !== "distance" && Math.abs(m.pitchProxy - b.pitchProxy) > u.pitchProxy) return "head_tilt";
    if (isTurn && !isLook && Math.abs(m.pitchProxy - b.pitchProxy) > u.pitchProxyDuringTurn) return "head_tilt";
    if (t !== "mouth" && m.mar > b.mar + u.marDelta) return "mouth_open";
    return null;
  }

  onReadyFrame() {}
  canPrompt() {
    return true;
  }

  // median over the last 3 frames of the "not a flat surface" residual
  planarity(obs, ctx) {
    if (!ctx.baseline.lm || !obs.landmarks) return 0;
    const r = planarResidual(ctx.baseline.lm, obs.landmarks);
    this.residuals = this.residuals || [];
    if (Number.isFinite(r)) this.residuals.push(r);
    if (this.residuals.length > 3) this.residuals.shift();
    const m = this.residuals.length ? median(this.residuals) : 0;
    this.metrics.peakResidual = Math.max(this.metrics.peakResidual || 0, +m.toFixed(3));
    return m;
  }
}

// ---------------------------------------------------------------- head turn
// Uses two independent signals:
//  * landmark parallax: the nose tip moves across the face much more than the
//    jaw outline on a real 3D head; on a flat photo it barely moves.
//  * pose model yaw magnitude.
// Samples of both are kept so the session can check they agree (correlation).
export class TurnChallenge extends Challenge {
  constructor(dir, cfg, rng, params = {}) {
    super(dir === "left" ? "turnLeft" : "turnRight", cfg, rng, params);
    this.dir = dir;
    // subject's LEFT = image RIGHT in an un-mirrored camera frame -> nose x increases
    this.sign = dir === "left" ? 1 : -1;
    this.stage = "turning";
    this.samples = [];
    this.poseSign = null;
  }

  needs() {
    return { pose: true, eyes: false };
  }

  isNeutral(obs, m, ctx) {
    const b = ctx.baseline;
    return this.poseNeutral(m, b);
  }

  instruction() {
    if (this.phase === "ready") return "Get ready…";
    if (this.stage === "returning") return "Now look back at the camera";
    return `Turn your head to your ${this.dir}`;
  }

  respond(obs, m, ctx) {
    const t = this.cfg.turn;
    const b = ctx.baseline;
    const raw = m.yawProxy - b.yawProxy;
    const d = raw * this.sign;
    const yaw = obs.yaw != null && b.yaw != null ? obs.yaw - b.yaw : null;
    if (yaw !== null) this.samples.push({ yaw, proxy: raw });

    if (this.stage === "turning") {
      if (this.startD === undefined) this.startD = d; // head position when the prompt appeared
      if (d < -t.wrongDirectionDelta) return { status: "failed", reason: "wrong_direction" };
      if (d - Math.max(0, this.startD) > t.minProxyDelta * 0.5) {
        const r = this.markMove(obs.t);
        if (r) return r;
      }
      const flatness = this.planarity(obs, ctx);
      this.progress = 0.8 * Math.min(clamp01(d / t.minProxyDelta), clamp01(flatness / t.minPlanarResidual));
      if (d >= t.minProxyDelta) {
        if ((yaw !== null && Math.abs(yaw) < t.minYawDeg) || flatness < t.minPlanarResidual) {
          this.hint = "Turn a little further";
          return null;
        }
        this.stage = "returning";
        this.metrics.peakProxy = +d.toFixed(3);
        if (yaw !== null) {
          this.metrics.peakYaw = +yaw.toFixed(1);
          this.poseSign = Math.sign(yaw) * this.sign;
        }
        ctx.emit({ type: "capture", label: this.type });
      }
      return null;
    }
    // returning to centre
    this.progress = 0.8 + 0.2 * clamp01(1 - Math.abs(raw) / t.minProxyDelta);
    if (Math.abs(raw) < t.centerDelta) {
      this.progress = 1;
      return { status: "passed" };
    }
    return null;
  }
}

// ---------------------------------------------------------------- look up / down
export class LookChallenge extends Challenge {
  constructor(dir, cfg, rng, params = {}) {
    super(dir === "up" ? "lookUp" : "lookDown", cfg, rng, params);
    this.dir = dir;
    // looking up moves the nose tip towards the eye line -> pitchProxy decreases
    this.sign = dir === "up" ? -1 : 1;
    this.stage = "moving";
  }

  needs() {
    return { pose: true, eyes: false };
  }

  isNeutral(obs, m, ctx) {
    const b = ctx.baseline;
    return this.poseNeutral(m, b);
  }

  instruction() {
    if (this.phase === "ready") return "Get ready…";
    if (this.stage === "returning") return "Now look back at the camera";
    return this.dir === "up" ? "Tilt your head up" : "Tilt your head down";
  }

  respond(obs, m, ctx) {
    const c = this.cfg.look;
    const b = ctx.baseline;
    const raw = m.pitchProxy - b.pitchProxy;
    const d = raw * this.sign;
    const pitch = obs.pitch != null && b.pitch != null ? obs.pitch - b.pitch : null;

    if (this.stage === "moving") {
      if (this.startD === undefined) this.startD = d; // head position when the prompt appeared
      if (d < -c.wrongDirectionDelta) return { status: "failed", reason: "wrong_direction" };
      if (d - Math.max(0, this.startD) > c.minProxyDelta * 0.5) {
        const r = this.markMove(obs.t);
        if (r) return r;
      }
      const flatness = this.planarity(obs, ctx);
      this.progress = 0.8 * Math.min(clamp01(d / c.minProxyDelta), clamp01(flatness / c.minPlanarResidual));
      if (d >= c.minProxyDelta) {
        if ((pitch !== null && Math.abs(pitch) < c.minPitchDeg) || flatness < c.minPlanarResidual) {
          this.hint = "Tilt a little further";
          return null;
        }
        this.stage = "returning";
        this.metrics.peakProxy = +d.toFixed(3);
        if (pitch !== null) this.metrics.peakPitch = +pitch.toFixed(1);
        ctx.emit({ type: "capture", label: this.type });
      }
      return null;
    }
    this.progress = 0.8 + 0.2 * clamp01(1 - Math.abs(raw) / c.minProxyDelta);
    if (Math.abs(raw) < c.centerDelta) {
      this.progress = 1;
      return { status: "passed" };
    }
    return null;
  }
}

// ---------------------------------------------------------------- blink
export class BlinkChallenge extends Challenge {
  constructor(cfg, rng, params = {}) {
    super("blink", cfg, rng, params);
    this.closedAt = null;
    this.lastScore = 0;
  }

  needs() {
    return { pose: false, eyes: true };
  }

  // "How closed are the eyes" from 0 (normal) to 1 (shut), measured against
  // THIS user's own open-eye baseline from calibration:
  //  * shape: eye aspect ratio from the landmarks, as a drop from baseline
  //  * model: drop in the eye model's "open" probability, per eye. An eye the
  //    model already reads as closed at baseline (glare, glasses) is ignored.
  // Either signal can register a blink: on some cameras one of them barely reacts.
  closedScore(obs, m, b) {
    const c = this.cfg.blink;
    const ratio = b.ear > 0 ? m.ear / b.ear : 1;
    const shape = clamp01((1 - ratio) / c.earDropFull);
    let model = 0;
    const p = obs.eyeOpenProb || (obs.eyesClosed ? obs.eyesClosed.map((x) => (x ? 0 : 1)) : null);
    const base = b.eyeOpen || [1, 1];
    if (p) {
      const drops = [];
      for (let i = 0; i < 2; i++) {
        if (base[i] >= c.minUsableEyeProb) drops.push(clamp01((base[i] - p[i]) / base[i]));
      }
      if (drops.length) model = drops.reduce((a, v) => a + v, 0) / drops.length;
    }
    this.lastScore = Math.max(shape, model);
    return this.lastScore;
  }

  isNeutral(obs, m, ctx) {
    return (
      this.closedScore(obs, m, ctx.baseline) < this.cfg.blink.openScore &&
      this.poseNeutral(m, ctx.baseline)
    );
  }

  readyHint(obs, m, ctx) {
    return this.poseHint(m, ctx.baseline) || "Keep your eyes open";
  }

  instruction() {
    return this.phase === "ready" ? "Get ready…" : "Blink slowly";
  }

  respond(obs, m, ctx) {
    const c = this.cfg.blink;
    const score = this.closedScore(obs, m, ctx.baseline);
    if (this.closedAt === null) {
      // a natural blink right as the prompt appears is ignored, not a failure
      if (score >= c.closedScore && obs.t - this.promptAt >= this.cfg.minReactionMs) {
        this.moveAt = obs.t;
        this.metrics.reactionMs = Math.round(obs.t - this.promptAt);
        this.closedAt = obs.t;
        this.metrics.peakScore = +score.toFixed(2);
        this.progress = 0.5;
        ctx.emit({ type: "capture", label: "blink" });
      }
      return null;
    }
    const closedFor = obs.t - this.closedAt;
    this.metrics.peakScore = Math.max(this.metrics.peakScore, +score.toFixed(2));
    if (score < c.openScore) {
      this.metrics.closedMs = Math.round(closedFor);
      this.progress = 1;
      return { status: "passed" };
    }
    if (closedFor > c.maxClosedMs) return { status: "failed", reason: "eyes_closed_too_long" };
    return null;
  }

  // users may need a few tries to blink "visibly"; allow until the step times out
  update(obs, m, ctx) {
    if (this.phase === "prompted" && this.moveAt === null) {
      const saved = this.cfg.maxReactionMs;
      this.cfg = { ...this.cfg, maxReactionMs: this.cfg.challengeTimeoutMs };
      const r = super.update(obs, m, ctx);
      this.cfg = { ...this.cfg, maxReactionMs: saved };
      return r;
    }
    return super.update(obs, m, ctx);
  }
}

// ---------------------------------------------------------------- open mouth
export class MouthChallenge extends Challenge {
  constructor(cfg, rng, params = {}) {
    super("mouth", cfg, rng, params);
    this.openAt = null;
  }

  mouthState(m, b) {
    const c = this.cfg.mouth;
    if (m.mar > b.mar + c.openDelta) return "open";
    if (m.mar < b.mar + c.closedDelta) return "closed";
    return "partial";
  }

  isNeutral(obs, m, ctx) {
    return (
      this.mouthState(m, ctx.baseline) === "closed" &&
      this.poseNeutral(m, ctx.baseline)
    );
  }

  readyHint(obs, m, ctx) {
    return this.poseHint(m, ctx.baseline) || "Close your mouth";
  }

  instruction() {
    if (this.phase === "ready") return "Get ready…";
    if (this.openAt !== null && this.progress >= 0.8) return "Now close your mouth";
    return "Open your mouth wide";
  }

  respond(obs, m, ctx) {
    const c = this.cfg.mouth;
    const state = this.mouthState(m, ctx.baseline);
    if (state === "open") {
      if (this.openAt === null) {
        const r = this.markMove(obs.t);
        if (r) return r;
        this.openAt = obs.t;
      }
      const held = obs.t - this.openAt;
      this.progress = 0.4 + 0.4 * clamp01(held / c.minOpenMs);
      if (held >= c.minOpenMs && !this.metrics.capturedOpen) {
        this.metrics.capturedOpen = true;
        this.metrics.peakMar = +m.mar.toFixed(3);
        ctx.emit({ type: "capture", label: "mouth" });
      }
      return null;
    }
    if (state === "closed" && this.openAt !== null) {
      if (obs.t - this.openAt >= c.minOpenMs || this.metrics.capturedOpen) {
        this.progress = 1;
        return { status: "passed" };
      }
      this.openAt = null; // opened too briefly; keep waiting
    }
    return null;
  }
}

// ---------------------------------------------------------------- distance (perspective)
// A real face seen from closer up shows perspective distortion: features near
// the middle of the face (nose, inner eye corners) grow faster than the jaw
// outline, which is further from the camera. A flat photo scales uniformly.
export class DistanceChallenge extends Challenge {
  constructor(cfg, rng, params = {}) {
    super("distance", cfg, rng, params);
    this.far = [];
    this.near = [];
    this.stage = "approach";
    this.farWidth = null;
    this.farRatio = null;
  }

  needs() {
    return { pose: false, eyes: false };
  }

  frontal(m, b) {
    return Math.abs(m.yawProxy - b.yawProxy) < this.cfg.distance.frontalProxy;
  }

  isNeutral(obs, m, ctx) {
    return this.frontal(m, ctx.baseline) && m.widthNorm <= this.cfg.distance.maxStartWidth;
  }

  readyHint(obs, m, ctx) {
    return m.widthNorm > this.cfg.distance.maxStartWidth
      ? "Move back a little"
      : this.poseHint(m, ctx.baseline) || "Hold still";
  }

  onReadyFrame(obs, m) {
    this.far.push({ w: m.widthNorm, r: m.perspRatio });
    if (this.far.length > this.cfg.distance.minSamples * 2) this.far.shift();
  }

  // only prompt once the face size has settled, so the "far" reference is real
  canPrompt() {
    const n = this.cfg.distance.minSamples;
    if (this.far.length < n) return false;
    const ws = this.far.slice(-n).map((s) => s.w);
    const stable = Math.max(...ws) / Math.min(...ws) < 1.04;
    if (stable) this.far = this.far.slice(-n);
    return stable;
  }

  instruction() {
    if (this.phase === "ready") return "Get ready…";
    if (this.stage === "return") return "Now move back";
    return "Move your face closer to the camera";
  }

  respond(obs, m, ctx) {
    const c = this.cfg.distance;
    if (this.farWidth === null) {
      const ws = this.far.map((s) => s.w).sort((a, b) => a - b);
      this.farWidth = ws[Math.floor(ws.length / 2)];
      this.farRatio = mean(this.far.map((s) => s.r));
    }
    const scale = m.widthNorm / this.farWidth;

    if (this.stage === "approach") {
      if (scale > 1 + (c.minScale - 1) * 0.5) {
        const r = this.markMove(obs.t);
        if (r) return r;
      }
      this.progress = 0.7 * clamp01((scale - 1) / (c.minScale - 1));
      if (scale >= c.minScale && this.frontal(m, ctx.baseline)) {
        this.near.push(m.perspRatio);
        if (this.near.length === 1) ctx.emit({ type: "capture", label: "distance" });
        if (this.near.length >= c.minSamples) {
          const nearRatio = mean(this.near);
          const gain = nearRatio / this.farRatio;
          this.metrics.scale = +scale.toFixed(2);
          this.metrics.perspectiveGain = +gain.toFixed(4);
          if (c.minPerspectiveGain && gain < c.minPerspectiveGain) return { status: "failed", reason: "flat_surface" };
          this.stage = "return";
        }
      } else if (scale >= c.minScale) {
        this.hint = "Keep looking straight at the camera";
      }
      return null;
    }
    this.progress = 0.7 + 0.3 * clamp01((c.minScale - scale) / (c.minScale - c.returnScale));
    if (scale <= c.returnScale) {
      this.progress = 1;
      return { status: "passed" };
    }
    return null;
  }
}

// ---------------------------------------------------------------- head circle
// The user moves their head so the nose traces a circle (like Face ID setup),
// from a random start point in a random direction. Head direction is measured
// relative to the calibration pose and mapped to SCREEN directions of the
// mirrored preview: 8 sectors, index k = k*45 degrees clockwise from "right".
// All 8 must be reached in order. Several sectors must also pass the
// flat-surface (homography) test, which a tilted or waved photo cannot.
const SECTOR_OF_START = { right: 0, down: 2, left: 4, up: 6 };
const mod8 = (v) => ((v % 8) + 8) % 8;

export class CircleChallenge extends Challenge {
  constructor(cfg, rng, params = {}) {
    super("circle", cfg, rng, params);
    const starts = ["up", "right", "down", "left"];
    this.start = starts.includes(this.params.start)
      ? this.params.start
      : starts[Math.floor(rng() * 4) % 4];
    this.dir = this.params.dir === "cw" || this.params.dir === "ccw"
      ? this.params.dir
      : rng() < 0.5
        ? "cw"
        : "ccw";
    // Reported back so the server can confirm the circle that was actually performed
    // is the one it issued.
    this.metrics.start = this.start;
    this.metrics.direction = this.dir;
    this.startIdx = SECTOR_OF_START[this.start];
    this.stepDir = this.dir === "cw" ? 1 : -1;
    this.stage = "toStart"; // toStart -> circling
    this.lit = new Array(8).fill(false);
    this.pos = null;
    this.count = 0;
    this.head = { angle: 0, r: 0 };
    this.samples = [];
    this.sectorResidual = new Array(8).fill(0);
    this.circleStartAt = null;
    this.backSince = null;
  }

  needs() {
    return { pose: true, eyes: false };
  }

  isNeutral(obs, m, ctx) {
    return this.poseNeutral(m, ctx.baseline);
  }

  instruction() {
    if (this.phase === "ready") return "Get ready…";
    if (this.stage === "toStart") return `Move your head ${this.start}`;
    return this.dir === "cw" ? "Slowly circle your head clockwise ↻" : "Slowly circle your head anticlockwise ↺";
  }

  // head direction on screen (preview is mirrored, so the user's left is screen left)
  headVector(m, b) {
    const c = this.cfg.circle;
    const sx = -(m.yawProxy - b.yawProxy) / c.yawScale;
    const sy = (m.pitchProxy - b.pitchProxy) / c.pitchScale;
    let angle = (Math.atan2(sy, sx) * 180) / Math.PI;
    if (angle < 0) angle += 360;
    return { r: Math.hypot(sx, sy), angle, idx: mod8(Math.round(angle / 45)) };
  }

  respond(obs, m, ctx) {
    const c = this.cfg.circle;
    const b = ctx.baseline;
    const h = this.headVector(m, b);
    this.head = { angle: h.angle, r: h.r };
    if (obs.yaw != null && b.yaw != null) this.samples.push({ yaw: obs.yaw - b.yaw, proxy: m.yawProxy - b.yawProxy });
    const flat = this.planarity(obs, ctx);

    if (this.stage === "toStart") {
      this.progress = 0.08 * clamp01(h.r / c.minRadius);
      if (h.r < c.minRadius) return null;
      // the first direction the head goes must be the requested start point
      const off = Math.min(mod8(h.idx - this.startIdx), mod8(this.startIdx - h.idx));
      if (off > 1) return { status: "failed", reason: "wrong_direction" };
      const r = this.markMove(obs.t);
      if (r) return r;
      this.stage = "circling";
      this.pos = h.idx;
      this.lit[h.idx] = true;
      this.circleStartAt = obs.t;
      this.sectorResidual[h.idx] = Math.max(this.sectorResidual[h.idx], flat);
      ctx.emit({ type: "capture", label: "circle-start" });
      return null;
    }

    if (obs.t - this.circleStartAt > c.maxCircleMs) return { status: "failed", reason: "too_slow" };
    if (h.r >= c.minRadius) {
      this.sectorResidual[h.idx] = Math.max(this.sectorResidual[h.idx], flat);
      const fwd = mod8((h.idx - this.pos) * this.stepDir);
      if (fwd === 1 || fwd === 2) {
        // moved on along the circle (2 = a sector skipped between frames)
        for (let k = 1; k <= fwd; k++) this.lit[mod8(this.pos + k * this.stepDir)] = true;
        this.count += fwd;
        this.pos = h.idx;
        this.backSince = null;
      } else if (fwd >= 5) {
        // going the wrong way round
        if (this.backSince === null) this.backSince = obs.t;
        if (obs.t - this.backSince > 500) this.hint = this.dir === "cw" ? "Go the other way: clockwise ↻" : "Go the other way: anticlockwise ↺";
        if (8 - fwd >= 3) return { status: "failed", reason: "wrong_direction" };
      }
    } else if (this.count > 0 && this.count < 8) {
      this.hint = "Keep your head moving in a wider circle";
    }
    this.progress = 0.08 + 0.92 * clamp01(this.count / 8);

    if (this.count >= 8) {
      const good = this.sectorResidual.filter((v) => v >= c.minPlanarResidual).length;
      this.metrics.circleMs = Math.round(obs.t - this.circleStartAt);
      this.metrics.parallaxSectors = good;
      this.metrics.sectorResidual = this.sectorResidual.map((v) => +v.toFixed(3));
      this.metrics.start = this.start;
      this.metrics.direction = this.dir;
      ctx.emit({ type: "capture", label: "circle-end" });
      if (good < c.minParallaxSectors) return { status: "failed", reason: "flat_surface" };
      this.progress = 1;
      return { status: "passed" };
    }
    return null;
  }
}

export function createChallenge(type, cfg, rng, params = {}) {
  switch (type) {
    case "turnLeft":
      return new TurnChallenge("left", cfg, rng, params);
    case "turnRight":
      return new TurnChallenge("right", cfg, rng, params);
    case "lookUp":
      return new LookChallenge("up", cfg, rng, params);
    case "lookDown":
      return new LookChallenge("down", cfg, rng, params);
    case "blink":
      return new BlinkChallenge(cfg, rng, params);
    case "mouth":
      return new MouthChallenge(cfg, rng, params);
    case "distance":
      return new DistanceChallenge(cfg, rng, params);
    case "circle":
      return new CircleChallenge(cfg, rng, params);
    default:
      throw new Error(`Unknown challenge: ${type}`);
  }
}

export const CHALLENGE_LABELS = {
  turnLeft: "Turn left",
  turnRight: "Turn right",
  lookUp: "Look up",
  lookDown: "Look down",
  blink: "Blink",
  mouth: "Open mouth",
  distance: "Move closer",
  circle: "Head circle",
};
