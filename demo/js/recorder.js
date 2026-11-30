// Records the camera stream with MediaRecorder.
// WebM (VP9/VP8) in Chrome, Edge and Firefox; MP4 (H.264) in Safari.

const CANDIDATES = [
  "video/webm;codecs=vp9",
  "video/webm;codecs=vp8",
  "video/webm",
  "video/mp4;codecs=avc1.42E01E",
  "video/mp4",
];

export function recordingSupported() {
  return typeof window.MediaRecorder !== "undefined";
}

export class SessionRecorder {
  /**
   * @param {MediaStream} stream camera stream (recorded as-is: un-mirrored, full resolution)
   * @param {{bitrate?: number}} opts high bitrate keeps the detail passive liveness needs
   */
  constructor(stream, { bitrate = 5_000_000 } = {}) {
    this.mimeType = CANDIDATES.find((t) => MediaRecorder.isTypeSupported(t)) || "";
    this.ext = this.mimeType.startsWith("video/mp4") ? "mp4" : "webm";
    this.bitrate = bitrate;
    this.chunks = [];
    this.recorder = new MediaRecorder(stream, {
      ...(this.mimeType ? { mimeType: this.mimeType } : {}),
      videoBitsPerSecond: bitrate,
    });
    this.recorder.ondataavailable = (e) => {
      if (e.data && e.data.size) this.chunks.push(e.data);
    };
    const track = stream.getVideoTracks()[0];
    this.settings = track ? track.getSettings() : {};
    this.startT = null;
  }

  /** Starts recording; resolves with the performance.now() time the video starts at. */
  start() {
    return new Promise((resolve, reject) => {
      this.recorder.onstart = () => {
        this.startT = performance.now();
        resolve(this.startT);
      };
      this.recorder.onerror = (e) => reject(e.error || e);
      this.recorder.start(250); // collect data every 250 ms
    });
  }

  /** Stops recording; resolves with the finished video. */
  stop() {
    return new Promise((resolve) => {
      if (this.recorder.state === "inactive") {
        resolve(this.result());
        return;
      }
      this.recorder.onstop = () => resolve(this.result());
      this.recorder.stop();
    });
  }

  cancel() {
    try {
      if (this.recorder.state !== "inactive") this.recorder.stop();
    } catch {
      /* ignore */
    }
    this.chunks = [];
  }

  result() {
    const type = this.recorder.mimeType || this.mimeType || "video/webm";
    return {
      blob: new Blob(this.chunks, { type }),
      mimeType: type,
      ext: this.ext,
      durationMs: this.startT ? Math.round(performance.now() - this.startT) : 0,
      width: this.settings.width || null,
      height: this.settings.height || null,
      frameRate: this.settings.frameRate || null,
      bitrate: this.bitrate,
    };
  }
}
