import { FaceEngine } from "./face-engine.js";
import { LivenessSession, FAILURE_MESSAGES } from "./liveness/session.js";
import { faceMetrics } from "./liveness/geometry.js";
import { SessionRecorder, recordingSupported } from "./recorder.js";
import {
  requestSession,
  verifySession,
  seededRng,
  SERVER_REASONS,
} from "./liveness/server-session.js";

const FRAME_W = 640;
const FRAME_H = 480;
const RECORD_FPS = 10;   // camera and recording rate; see startCamera()
const RING = 2 * Math.PI * 48;
const PARAMS = new URLSearchParams(location.search);
const SAVE_URL = document.body.dataset.saveUrl ?? "api/v1/recordings"; // "" disables saving to the server
const DEBUG = PARAMS.has("debug");

// framing (before recording): one face, sensible size, centred, held still
const FRAMING = { minWidth: 0.2, maxWidth: 0.55, maxCenter: 0.14, maxMove: 0.03, holdMs: 600 };

const $ = (id) => document.getElementById(id);
const el = {
  start: $("screen-start"),
  check: $("screen-check"),
  result: $("screen-result"),
  video: $("video"),
  frame: $("frame"),
  ring: $("ring-fg"),
  circleRing: $("circle-ring"),
  headDot: $("head-dot"),
  rec: $("rec"),
  cue: $("cue"),
  overlay: $("overlay"),
  steps: $("steps"),
  resultAnalysis: $("result-analysis"),
  instruction: $("instruction"),
  hint: $("hint"),
  cameraSelect: $("camera-select"),
  resultPhoto: $("result-photo"),
  resultTitle: $("result-title"),
  resultText: $("result-text"),
  resultDetail: $("result-detail"),
  resultFiles: $("result-files"),
  altButton: $("btn-alt"),
  debug: $("debug"),
};
const frameCtx = el.frame.getContext("2d", { willReadFrequently: true });

let engine = null;
let enginePromise = null;
let stream = null;
let session = null;
let recorder = null;
let recStartT = 0;
let frameLog = [];
let cropInfo = null;
let running = false;
let stage = "idle"; // idle | framing | session
let captures = {};
let loopToken = 0; // guards against two loops after a camera switch
let mode = PARAMS.get("mode") === "classic" ? "classic" : "circle";
let downloadUrls = [];

// ------------------------------------------------------------------ screens
function show(screen) {
  for (const s of [el.start, el.check, el.result]) s.classList.toggle("hidden", s !== screen);
}

function setOverlay(text) {
  el.overlay.textContent = text || "";
  el.overlay.classList.toggle("hidden", !text);
}

// ------------------------------------------------------------------ models
function loadEngine() {
  if (!enginePromise) {
    engine = new FaceEngine({ modelPath: "models/", wasmPath: "ort/" });
    enginePromise = engine
      .load((done, total) => setOverlay(`Loading face models… ${done}/${total}`))
      .catch((e) => {
        enginePromise = null;
        throw e;
      });
  }
  return enginePromise;
}

// ------------------------------------------------------------------ camera
async function startCamera(deviceId) {
  stopCamera();
  // RECORD_FPS caps the camera, and so the recording. The checks here work down to
  // 6 fps, and the server has to track every frame it is sent: at 30 fps a 13 s check
  // is 400 frames to follow, at 10 fps it is 130, for the same head movement.
  const size = { width: { ideal: 1280 }, height: { ideal: 720 },
                 frameRate: { ideal: RECORD_FPS, max: RECORD_FPS } };
  const video = deviceId ? { deviceId: { exact: deviceId }, ...size } : { facingMode: "user", ...size };
  try {
    stream = await navigator.mediaDevices.getUserMedia({ video, audio: false });
  } catch (e) {
    // some cameras/drivers reject resolution hints; retry with the simplest request
    if (["OverconstrainedError", "NotReadableError", "AbortError", "TypeError"].includes(e.name)) {
      console.warn("[liveness] camera rejected preferred settings, retrying with defaults", e);
      stream = await navigator.mediaDevices.getUserMedia({ video: deviceId ? { deviceId } : true, audio: false });
    } else {
      throw e;
    }
  }
  el.video.srcObject = stream;
  await el.video.play().catch(() => {});
  if (!el.video.videoWidth) {
    await new Promise((resolve) => {
      el.video.addEventListener("loadedmetadata", resolve, { once: true });
      setTimeout(resolve, 3000);
    });
  }
  await fillCameraList();
}

function stopCamera() {
  if (stream) stream.getTracks().forEach((t) => t.stop());
  stream = null;
  el.video.srcObject = null;
}

async function fillCameraList() {
  const devices = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === "videoinput");
  const current = stream && stream.getVideoTracks()[0].getSettings().deviceId;
  el.cameraSelect.innerHTML = "";
  devices.forEach((d, i) => {
    const o = document.createElement("option");
    o.value = d.deviceId;
    o.textContent = d.label || `Camera ${i + 1}`;
    o.selected = d.deviceId === current;
    el.cameraSelect.appendChild(o);
  });
  el.cameraSelect.classList.toggle("hidden", devices.length < 2);
}

// draw the video into the raw frame canvas, keeping the aspect ratio ("cover")
function grabFrame() {
  const v = el.video;
  const vw = v.videoWidth;
  const vh = v.videoHeight;
  if (!vw || !vh) return false;
  const scale = Math.max(FRAME_W / vw, FRAME_H / vh);
  const sw = FRAME_W / scale;
  const sh = FRAME_H / scale;
  const sx = (vw - sw) / 2;
  const sy = (vh - sh) / 2;
  frameCtx.drawImage(v, sx, sy, sw, sh, 0, 0, FRAME_W, FRAME_H);
  // how analysis-frame coordinates map back to video pixels (saved with the recording)
  cropInfo = { videoWidth: vw, videoHeight: vh, scale, offsetX: sx, offsetY: sy };
  return true;
}

// ------------------------------------------------------------------ flow

// The session the server issued for this check: its plan, its per-step parameters,
// its nonce. Held for the whole attempt and spent once, when the result is verified.
let issued = null;

async function obtainSession() {
  issued = await requestSession(mode);
  return issued;
}

function newSession() {
  if (!issued) throw new Error("No session was issued by the server.");
  return new LivenessSession({
    config: { ...(window.LIVENESS_CONFIG || {}), mode: issued.mode || mode },
    plan: issued.plan,
    stepParams: issued.stepParams,
    rng: seededRng(issued.seed),
  });
}

async function start() {
  show(el.check);
  render(null);
  setOverlay("Starting camera…");
  captures = {};
  clearDownloads();
  // start the camera and load the models in parallel, but report each failure separately
  const camera = (async () => {
    if (!window.isSecureContext) {
      throw Object.assign(new Error("Page is not opened from localhost or HTTPS"), { name: "InsecureContext" });
    }
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      throw Object.assign(new Error("navigator.mediaDevices is unavailable"), { name: "NoCameraApi" });
    }
    await startCamera();
  })().then(
    () => null,
    (e) => e
  );
  const models = loadEngine().then(
    () => null,
    (e) => e
  );
  // The server issues the challenge plan. Fetch it alongside the camera and models so
  // it costs no extra wait, but treat a failure as fatal: without a session there is
  // nothing to run and nothing the server would accept afterwards.
  const session = obtainSession().then(
    () => null,
    (e) => e
  );
  const [camErr, modelErr, sessionErr] = await Promise.all([camera, models, session]);
  if (sessionErr && !camErr && !modelErr) {
    console.error("[liveness] session error", sessionErr);
    stopCamera();
    setOverlay("");
    showResult(
      false,
      "We could not start a check. The server that issues them did not answer.",
      true,
      `${sessionErr.name || "Error"}: ${sessionErr.message || sessionErr}`
    );
    return;
  }
  if (camErr || modelErr) {
    if (camErr) console.error("[liveness] camera error", camErr);
    if (modelErr) console.error("[liveness] model loading error", modelErr);
    stopCamera();
    setOverlay("");
    // multi-threaded runtime failed on this device: reload once in single-thread mode
    if (modelErr && !camErr && engine && engine.threads > 1 && !PARAMS.has("threads")) {
      location.search = `?threads=1&autostart=1${mode === "classic" ? "&mode=classic" : ""}`;
      return;
    }
    const err = camErr || modelErr;
    showResult(false, camErr ? cameraHelp(camErr) : MODEL_HELP, true, `${err.name || "Error"}: ${err.message || err}`);
    return;
  }
  setOverlay("");
  beginFraming();
}

// framing is NOT recorded: the video only contains the check itself
function beginFraming() {
  session = newSession();
  stage = "framing";
  framing.since = null;
  framing.last = null;
  el.debug.classList.toggle("hidden", !DEBUG);
  running = true;
  loop();
}

const framing = { since: null, last: null };

async function beginSession() {
  if (stream && recordingSupported()) {
    try {
      recorder = new SessionRecorder(stream);
      recStartT = await recorder.start();
    } catch (e) {
      console.error("[liveness] recording could not start; continuing without video", e);
      recorder = null;
      recStartT = performance.now();
    }
  } else {
    recorder = null;
    recStartT = performance.now();
  }
  frameLog = [];
  el.rec.classList.toggle("hidden", !recorder);
  stage = "session";
}

function stopRunning() {
  running = false;
  loopToken++;
  if (recorder) recorder.cancel();
  recorder = null;
  el.rec.classList.add("hidden");
}

function cancel() {
  stopRunning();
  stopCamera();
  stage = "idle";
  show(el.start);
}

async function loop() {
  const my = ++loopToken;
  let errors = 0;
  while (running && my === loopToken) {
    if (grabFrame()) {
      try {
        if (stage === "framing") {
          const obs = await engine.analyze(el.frame, {});
          if (!running || my !== loopToken) break;
          if (DEBUG) showDebug(obs);
          if (frameReady(obs)) await beginSession();
        } else {
          const obs = await engine.analyze(el.frame, session.needs());
          if (!running || my !== loopToken) break;
          const view = session.update(obs);
          logFrame(obs, view);
          if (DEBUG) showDebug(obs);
          render(view);
          errors = 0;
          for (const ev of session.drainEvents()) {
            if (ev.type === "capture") captures[ev.label] = el.frame.toDataURL("image/jpeg", 0.85);
            if (ev.type === "done") {
              running = false;
              await finish();
            }
          }
        }
      } catch (e) {
        console.error("[liveness] frame error", e);
        if (++errors > 15) {
          stopRunning();
          stopCamera();
          showResult(false, "Face analysis stopped working on this device.", true);
          return;
        }
      }
    }
    await new Promise((r) => requestAnimationFrame(r));
  }
}

// one face, big enough, centred and still for a moment -> start recording
function frameReady(obs) {
  renderSteps(session.view().steps, -1);
  el.instruction.textContent = "Position your face in the circle";
  let hint = "";
  let ok = false;
  if (!obs.faceCount) hint = "We can't see your face";
  else if (obs.faceCount > 1) hint = "Only one person should be in the frame";
  else if (obs.landmarks) {
    const m = faceMetrics(obs.landmarks, obs.frameW);
    const cx = m.center[0] / obs.frameW - 0.5;
    const cy = m.center[1] / obs.frameH - 0.5;
    if (m.widthNorm < FRAMING.minWidth) hint = "Move a little closer";
    else if (m.widthNorm > FRAMING.maxWidth) hint = "Move back a little";
    else if (Math.hypot(cx, cy * 0.75) > FRAMING.maxCenter) hint = "Center your face in the circle";
    else {
      const moved = framing.last ? Math.hypot(m.center[0] - framing.last[0], m.center[1] - framing.last[1]) / obs.frameW : 0;
      framing.last = m.center;
      if (moved > FRAMING.maxMove) {
        hint = "Hold still";
        framing.since = null;
      } else {
        ok = true;
      }
    }
  }
  if (!ok) framing.since = null;
  else if (framing.since === null) framing.since = obs.t;
  el.hint.textContent = hint || (ok ? "Hold still…" : "");
  el.hint.classList.remove("error");
  return ok && obs.t - framing.since >= FRAMING.holdMs;
}

// compact per-frame log saved next to the video (times in ms from the start of the video)
function logFrame(obs, view) {
  const r1 = (v) => (v == null ? null : Math.round(v * 10) / 10);
  frameLog.push({
    t: Math.round(obs.t - recStartT),
    faces: obs.faceCount,
    bbox: obs.bbox ? obs.bbox.map(r1) : null,
    landmarks: obs.landmarks ? obs.landmarks.map(r1) : null,
    yaw: r1(obs.yaw),
    pitch: r1(obs.pitch),
    roll: r1(obs.roll),
    eyeOpen: obs.eyeOpenProb ? obs.eyeOpenProb.map((v) => Math.round(v * 100) / 100) : null,
    phase: view.phase,
    step: view.current ? view.current.type : null,
    stepPhase: view.current ? view.current.stage || view.current.phase : null,
  });
}

async function finish() {
  stage = "idle";
  const summary = session.result();
  let passed = summary.passed;
  let message = FAILURE_MESSAGES[summary.reason] || "";

  // stop and save the recording (passed AND failed sessions: both are useful for analysis)
  setOverlay("Saving recording…");
  let video = null;
  if (recorder) {
    video = await recorder.stop();
    recorder = null;
  }
  el.rec.classList.add("hidden");
  stopCamera();
  const meta = buildMetadata(summary, video);

  // The recording is only worth sending if the check passed here first. A failed
  // attempt is the user's to retry, and uploading it would spend bandwidth and a
  // server-side analysis on a video already known not to show the scenario. The
  // session stays unredeemed, so the retry gets a fresh one.
  const sendToServer = passed && !!issued;
  const saved = sendToServer
    ? await saveRecording(video, meta)
    : { ok: false, reason: "not sent: the check did not pass on this device" };
  setOverlay("");

  // The browser's own verdict can be rewritten from dev tools, so it is only
  // evidence: passing here is what gets the recording sent, never what decides the
  // result. The server spends the session and decides from the video — passive
  // liveness on its first frame, then tracking the face across it, then checking the
  // movement really is the scenario it asked for.
  let serverVerdict = null;
  // A server that does not store recordings still gets the video, inline with verify.
  const hasVideo = !!(video && video.blob && video.blob.size);
  if (sendToServer && !saved.id && !hasVideo) {
    // The video is the evidence. Without it the server could only look at a handful of
    // stills, which cannot show whether the movement between them ever happened, so
    // this is reported as a failure rather than quietly checked the weaker way.
    passed = false;
    message =
      "We could not send the recording to the server, so the check could not be " +
      "confirmed. Please try again.";
    issued = null;
  } else if (sendToServer) {
    setOverlay("Checking the recording…");
    try {
      serverVerdict = await verifySession(
        issued,
        { ...meta, recordingId: saved.id || null },
        captures,
        saved.id,
        saved.id ? null : video
      );
      passed = serverVerdict.passed === true;
      if (!passed) {
        message =
          SERVER_REASONS[serverVerdict.reason] ||
          FAILURE_MESSAGES[serverVerdict.reason] ||
          "The server did not accept this check.";
      }
    } catch (e) {
      console.error("[liveness] verification failed", e);
      passed = false;
      message = e.sessionRejected
        ? e.message
        : "We could not reach the server to confirm the check.";
    }
    setOverlay("");
    // A session is single-use: whatever happened, this one is spent.
    issued = null;
  }

  window.dispatchEvent(
    new CustomEvent("liveness:complete", { detail: { ...meta, passed, saved, server: serverVerdict } })
  );
  if (DEBUG) console.log("[liveness] result", meta, saved);
  showResult(passed, message);
  renderAnalysis(serverVerdict);
  showFiles(video, meta, saved);
}

function buildMetadata(summary, video) {
  const rel = (t) => (t == null ? null : Math.round(t - recStartT));
  return {
    format: "liveness-recording/1",
    createdAt: new Date().toISOString(),
    userAgent: navigator.userAgent,
    mode,
    passed: summary.passed,
    reason: summary.reason,
    timeBase: "milliseconds from the start of the video (about ±50 ms)",
    video: video
      ? {
          mimeType: video.mimeType,
          width: video.width,
          height: video.height,
          frameRate: video.frameRate,
          bitrate: video.bitrate,
          durationMs: video.durationMs,
          sizeBytes: video.blob.size,
        }
      : null,
    // landmarks/boxes are in a 640x480 centre crop of the video:
    // videoX = offsetX + x / scale, videoY = offsetY + y / scale
    analysisFrame: { width: FRAME_W, height: FRAME_H, ...cropInfo },
    plan: summary.plan,
    steps: summary.steps,
    failures: summary.failures.map((f) => ({ ...f, t: rel(f.t) })),
    timeline: summary.timeline.map((e) => ({ ...e, t: rel(e.t) })),
    parallax: summary.parallax,
    identity: summary.identity,
    baseline: summary.baseline,
    frames: frameLog,
  };
}

// Saves to the local Node server (npm start) -> recordings/ folder.
// Replies are enveloped as {success, code, message, data}; the id is in `data`.
const unwrap = (body) => (body && typeof body === "object" && body.data) || body || {};

// Set once the server answers 403: it does not store recordings, so stop uploading them.
let recordingStorageOff = false;

async function saveRecording(video, meta) {
  if (!SAVE_URL || recordingStorageOff) return { ok: false, reason: "disabled" };
  try {
    let id = null;
    if (video && video.blob.size) {
      const r = await fetch(`${SAVE_URL}?ext=${video.ext}`, {
        method: "POST",
        headers: { "Content-Type": video.mimeType.split(";")[0] },
        body: video.blob,
      });
      if (r.status === 403) {
        recordingStorageOff = true;
        return { ok: false, reason: "disabled" };
      }
      if (!r.ok) throw new Error(`video upload failed: HTTP ${r.status}`);
      const data = unwrap(await r.json());
      id = data.id;
      if (!id) throw new Error("the server did not return a recording id");
      meta.video.file = data.file;
    } else {
      const r = await fetch(`${SAVE_URL}?ext=none`, { method: "POST", body: "" });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      id = unwrap(await r.json()).id;
    }
    const r2 = await fetch(`${SAVE_URL}/${id}/meta`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(meta),
    });
    if (!r2.ok) throw new Error(`metadata upload failed: HTTP ${r2.status}`);
    const data2 = unwrap(await r2.json());
    return { ok: true, id, files: [meta.video && meta.video.file, data2.file].filter(Boolean) };
  } catch (e) {
    console.warn("[liveness] could not save to the server; offering downloads instead", e);
    return { ok: false, reason: String(e.message || e) };
  }
}

function clearDownloads() {
  downloadUrls.forEach((u) => URL.revokeObjectURL(u));
  downloadUrls = [];
  el.resultFiles.innerHTML = "";
}

function showFiles(video, meta, saved) {
  clearDownloads();
  const parts = [];
  if (saved.ok) {
    parts.push(`<p class="small muted">Saved on the server: ${saved.files.map((f) => `<code>recordings/${f}</code>`).join(" and ")}</p>`);
  } else if (saved.reason !== "disabled") {
    parts.push(`<p class="small hint">Couldn't save to the server. Download the files instead:</p>`);
  }
  const stamp = new Date().toISOString().replace(/[:.]/g, "-");
  const links = [];
  if (video && video.blob.size) {
    const u = URL.createObjectURL(video.blob);
    downloadUrls.push(u);
    links.push(`<a href="${u}" download="liveness-${stamp}.${video.ext}">Download video</a>`);
  }
  const mu = URL.createObjectURL(new Blob([JSON.stringify(meta, null, 1)], { type: "application/json" }));
  downloadUrls.push(mu);
  links.push(`<a href="${mu}" download="liveness-${stamp}.json">Download data</a>`);
  parts.push(`<p class="small links">${links.join(" · ")}</p>`);
  el.resultFiles.innerHTML = parts.join("");
}

const MODEL_HELP =
  "The face models could not be loaded. Make sure you started the page with npm start (or start-windows.cmd) and opened the address it prints, then reload the page.";

function cameraHelp(e) {
  switch (e.name) {
    case "NotAllowedError":
    case "SecurityError":
      return "Camera access is blocked. Click the camera icon in the address bar and allow the camera, then try again. On Windows also check Settings > Privacy & security > Camera: \"Camera access\" and \"Let desktop apps access your camera\" must be on.";
    case "NotReadableError":
    case "AbortError":
    case "TrackStartError":
      return "The camera is being used by another app or could not be started. Close apps that may be using it (Teams, Zoom, Skype, the Camera app, other browser tabs), then try again.";
    case "NotFoundError":
    case "OverconstrainedError":
    case "DevicesNotFoundError":
      return "No camera was found. Connect a camera (or enable it in your device settings) and try again.";
    case "InsecureContext":
      return "The camera only works when the page is opened from http://localhost or over HTTPS. Start it with npm start and open the address it prints.";
    case "NoCameraApi":
      return "This browser cannot access the camera. Use a recent version of Chrome, Edge, Firefox or Safari.";
    default:
      return "The camera could not be started.";
  }
}

// What the server found in the recording. `video` is the analysis block from the
// verify reply: how many frames it read and tracked, what passive liveness said about
// the first frame, and how each step of the scenario came out.
const STEP_LABELS = {
  circle: "Head circle",
  blink: "Blink",
  turnLeft: "Turn left",
  turnRight: "Turn right",
  lookUp: "Look up",
  lookDown: "Look down",
};

function renderAnalysis(verdict) {
  const box = el.resultAnalysis;
  if (!box) return;
  const video = verdict && verdict.video;
  if (!video) {
    box.classList.add("hidden");
    box.innerHTML = "";
    return;
  }
  const rows = [];

  const passive = video.passive || {};
  if (passive.ok) {
    const score = typeof passive.score === "number" ? ` · ${(passive.score * 100).toFixed(1)}%` : "";
    rows.push(row(passive.live !== false, "Real person (first frame)", (passive.verdict || "") + score));
  } else {
    rows.push(row(false, "Real person (first frame)", passive.error || "could not check"));
  }

  const tracked = video.tracked || 0;
  const frames = video.frames || 0;
  rows.push(row(tracked > 0, "Face tracked", `${tracked} of ${frames} frames`));

  for (const step of video.steps || []) {
    const label = STEP_LABELS[step.type] || step.type;
    let note = "";
    if (step.type === "circle") {
      const want = step.expected || {};
      note = `asked for ${want.start} · ${want.direction === "ccw" ? "anticlockwise" : "clockwise"}`;
      if (step.actual_direction) note += ` — saw ${step.actual_direction === "ccw" ? "anticlockwise" : "clockwise"}`;
      if (step.sectors_visited) note += `, ${step.sectors_visited.length}/8 directions`;
    } else if (typeof step.peak_deg === "number") {
      note = `${Math.abs(step.peak_deg).toFixed(0)}°`;
    }
    if (!step.passed && step.reason) note = (SERVER_REASONS[step.reason] || step.reason) + (note ? ` (${note})` : "");
    rows.push(row(step.passed, label, note));
  }

  box.innerHTML =
    '<p class="analysis-title">What the server checked in your recording</p>' + rows.join("");
  box.classList.remove("hidden");

  function row(ok, label, note) {
    return (
      `<div class="analysis-row ${ok ? "ok" : "bad"}">` +
      `<span class="analysis-mark">${ok ? "✓" : "✕"}</span>` +
      `<span class="analysis-label">${esc(label)}</span>` +
      `<span class="analysis-note">${esc(note || "")}</span></div>`
    );
  }
}

function esc(s) {
  return String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
}

function showResult(passed, message, setupError = false, detail = "") {
  show(el.result);
  const photo = captures.final || captures.baseline;
  el.resultPhoto.className = "result-photo " + (passed ? "ok" : "bad");
  el.resultPhoto.style.backgroundImage = passed && photo ? `url(${photo})` : "";
  el.resultPhoto.textContent = passed ? "" : "✕";
  el.resultTitle.textContent = passed ? "You're verified" : setupError ? "Can't start" : "Check failed";
  el.resultDetail.textContent = detail ? `Details: ${detail}` : "";
  el.resultText.textContent = passed
    ? "Liveness confirmed. Thanks for your patience."
    : setupError
    ? message
    : `We couldn't confirm you're a live person. ${message} Make sure your face is well lit, only you are in the frame, and follow each instruction when it appears.`;
  // offer the other method after a failure
  const showAlt = !passed && !setupError;
  el.altButton.classList.toggle("hidden", !showAlt);
  el.altButton.textContent = mode === "circle" ? "Try the step-by-step check instead" : "Try the head-circle check instead";
}

// ------------------------------------------------------------------ debug readout (?debug)
let lastDebugT = 0;
function showDebug(obs) {
  const fps = lastDebugT ? 1000 / (obs.t - lastDebugT) : 0;
  lastDebugT = obs.t;
  const b = session && session.baseline;
  const parts = [`faces ${obs.faceCount}`, `${fps.toFixed(0)} fps`];
  if (obs.landmarks) {
    const m = faceMetrics(obs.landmarks, obs.frameW);
    if (b) {
      parts.push(`eye shape ${Math.round((m.ear / b.ear) * 100)}% of baseline`);
      parts.push(`turn ${(m.yawProxy - b.yawProxy).toFixed(2)}`);
      parts.push(`tilt ${(m.pitchProxy - b.pitchProxy).toFixed(2)}`);
      parts.push(`mouth ${(m.mar - b.mar).toFixed(2)}`);
    }
    parts.push(`size ${(m.widthNorm * 100).toFixed(0)}%`);
  }
  if (obs.eyeOpenProb) parts.push(`eye model open L ${obs.eyeOpenProb[0].toFixed(2)} R ${obs.eyeOpenProb[1].toFixed(2)}`);
  const cur = session && session.current;
  if (cur && cur.type === "blink") parts.push(`blink score ${cur.lastScore.toFixed(2)} (closed at ≥ 0.50)`);
  if (cur && cur.type === "circle") parts.push(`circle r ${cur.head.r.toFixed(2)} (need ≥ 1) · ${cur.count}/8`);
  if (obs.yaw != null) parts.push(`pose yaw ${obs.yaw.toFixed(0)} pitch ${obs.pitch.toFixed(0)}`);
  if (recorder) parts.push(`rec ${((performance.now() - recStartT) / 1000).toFixed(1)} s`);
  el.debug.textContent = parts.join(" · ");
}

// ------------------------------------------------------------------ rendering
const CUES = {
  turnLeft: ["←", "left"], // preview is mirrored, so the user's left is screen left
  turnRight: ["→", "right"],
  lookUp: ["↑", "up"],
  lookDown: ["↓", "down"],
};
const START_CUES = { up: ["↑", "up"], right: ["→", "right"], down: ["↓", "down"], left: ["←", "left"] };

// 8 ring segments around the preview, index k centred at k*45 degrees clockwise from "right"
(function buildCircleRing() {
  const pt = (deg, r) => {
    const a = (deg * Math.PI) / 180;
    return `${(50 + r * Math.cos(a)).toFixed(2)} ${(50 + r * Math.sin(a)).toFixed(2)}`;
  };
  let html = "";
  for (let k = 0; k < 8; k++) {
    const a0 = k * 45 - 18;
    const a1 = k * 45 + 18;
    html += `<path class="seg" data-k="${k}" d="M ${pt(a0, 46.5)} A 46.5 46.5 0 0 1 ${pt(a1, 46.5)}" />`;
  }
  el.circleRing.insertAdjacentHTML("afterbegin", html);
})();
const segs = [...el.circleRing.querySelectorAll(".seg")];

function renderSteps(steps, activeIndex) {
  if (el.steps.children.length !== steps.length) {
    el.steps.innerHTML = steps.map((s) => `<li>${s.label}</li>`).join("");
  }
  steps.forEach((s, i) => {
    const li = el.steps.children[i];
    li.className = s.status === "passed" ? "passed" : s.status === "failed" ? "failed" : i === activeIndex ? "active" : "";
    li.textContent = (s.status === "passed" ? "✓ " : "") + s.label;
  });
}

function render(view) {
  if (!view) {
    el.steps.innerHTML = "";
    el.instruction.textContent = "Please wait";
    el.hint.textContent = "";
    el.ring.style.strokeDashoffset = RING;
    el.ring.style.opacity = 0;
    el.circleRing.classList.add("hidden");
    el.cue.classList.add("hidden");
    return;
  }
  const active = view.phase === "calibrating" ? -1 : view.stepIndex;
  renderSteps(view.steps, view.steps[active] && view.steps[active].status === "passed" ? -1 : active);

  el.instruction.textContent = view.instruction;
  el.hint.textContent = view.retryReason || view.hint || "";
  el.hint.classList.toggle("error", !!view.retryReason);

  const c = view.current;
  const circle = c && c.type === "circle" && c.phase === "prompted" ? c.circle : null;

  // progress ring (normal steps) or segmented circle ring (head circle)
  const prog = Math.max(0, Math.min(1, view.stepProgress));
  el.ring.style.strokeDashoffset = RING * (1 - prog);
  el.ring.style.opacity = !circle && prog > 0.01 ? 1 : 0;
  el.circleRing.classList.toggle("hidden", !circle);
  el.ring.parentNode.classList.toggle("circle-active", !!circle);
  if (circle) {
    segs.forEach((p, k) => {
      p.classList.toggle("lit", circle.lit[k]);
      p.classList.toggle("target", circle.stage === "toStart" && k === circle.startIdx);
    });
    const r = Math.min(circle.head.r, 1.25) / 1.25;
    const a = (circle.head.angle * Math.PI) / 180;
    el.headDot.setAttribute("cx", (50 + 36 * r * Math.cos(a)).toFixed(2));
    el.headDot.setAttribute("cy", (50 + 36 * r * Math.sin(a)).toFixed(2));
  }

  let cue = null;
  if (c && c.phase === "prompted") {
    if (circle && circle.stage === "toStart") cue = START_CUES[circle.start];
    else if (circle) cue = [circle.dir === "cw" ? "↻" : "↺", "center"];
    else if (c.stage !== "returning" && c.stage !== "return") cue = CUES[c.type];
  }
  el.cue.classList.toggle("hidden", !cue);
  if (cue) {
    el.cue.textContent = cue[0];
    el.cue.className = "cue " + cue[1];
  }
}

// ------------------------------------------------------------------ events
$("btn-start").addEventListener("click", start);
$("btn-retry").addEventListener("click", start);
$("btn-cancel").addEventListener("click", cancel);
el.altButton.addEventListener("click", () => {
  mode = mode === "circle" ? "classic" : "circle";
  start();
});
el.cameraSelect.addEventListener("change", async () => {
  if (!running) return;
  stopRunning(); // discards any partial recording
  try {
    await startCamera(el.cameraSelect.value);
  } catch (e) {
    console.error(e);
  }
  beginFraming();
});
window.addEventListener("pagehide", () => {
  stopRunning();
  stopCamera();
});
// Warm models (and the WASM runtime) while the user reads the start screen so the
// first Start click is not waiting on ~50 MB of first-time downloads.
if (!PARAMS.has("autostart")) {
  loadEngine().catch((e) => console.warn("[liveness] background model preload failed", e));
}
if (PARAMS.has("autostart")) start();
