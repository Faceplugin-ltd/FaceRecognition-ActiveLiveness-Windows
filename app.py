#!/usr/bin/env python3
"""Face Recognition + Liveness Detection demo API (Windows).

One server for both native SDKs, plus the static demo page in ``demo/``.

It is the union of the two source apps' APIs:

* recognition  ``/detect`` ``/quality`` ``/match`` ``/feature`` ``/similarity``
* liveness     ``/liveness``

and adds the part that makes the demo trustworthy: the server owns the
active-liveness session.

    POST /api/v1/liveness/session                  issue a check (plan, parameters, nonce)
    POST /api/v1/liveness/session/<id>/verify      redeem it and get the real verdict

The browser is handed a plan and must run exactly that; it cannot invent one, reuse an
old one, or simply declare that it passed. See ``liveness_session.py``.

Routes are served under ``/api/v1`` and the legacy ``/api`` prefix, matching the source
apps.
"""

from __future__ import annotations

import io
import json
import logging
import os
import re
import secrets
import shutil
import tempfile
import time
from datetime import datetime
from pathlib import Path

from flask import Flask, Request, Response, request, send_from_directory
from werkzeug.exceptions import HTTPException

import http_body
import license_ux
import liveness_session
import sdk
import video_analysis

ROOT = Path(__file__).resolve().parent
DEMO_DIR = ROOT / "demo"
API_VERSION = "1.0.0"

MAX_UPLOAD_MB = int(os.environ.get("FACESDK_MAX_UPLOAD_MB", "64"))
RECORDINGS_DIR = Path(os.environ.get("FACESDK_RECORDINGS", str(ROOT / "recordings")))
# Recordings hold biometric data. On by default to match the demo as shipped; set
# FACESDK_RECORDINGS_ENABLED=0 to turn it off. The page then sends the video with the
# verify request instead, and the server deletes it as soon as it has been analysed.
RECORDINGS_ENABLED = os.environ.get("FACESDK_RECORDINGS_ENABLED", "1") != "0"
# OpenCV decodes from a path, so an inline video lives here for the length of one
# analysis. Default is the system temp folder; point it at a RAM disk to keep it off disk.
SCRATCH_DIR = os.environ.get("FACESDK_SCRATCH") or None


class InMemoryRequest(Request):
    """Keep uploaded files in memory; Werkzeug spools anything over 500 KB to disk."""

    # The page's result carries a per-frame log, often past Werkzeug's 500 KB field cap.
    max_form_memory_size = int(MAX_UPLOAD_MB * 1024 * 1024)

    def _get_file_stream(self, total_content_length, content_type, filename=None, content_length=None):
        return io.BytesIO()


log = logging.getLogger("face_demo")
app = Flask(__name__, static_folder=None)
app.request_class = InMemoryRequest
app.config["MAX_CONTENT_LENGTH"] = int(MAX_UPLOAD_MB * 1024 * 1024)

analyzer = video_analysis.VideoAnalyzer(
    # face_attribute is only the blink fallback. Tracking measures eye openness itself.
    liveness_fn=sdk.liveness, detect_fn=sdk.face_attribute, tracker=sdk
)
sessions = liveness_session.SessionStore(liveness_fn=sdk.liveness, analyzer=analyzer)


def route(path: str, methods: list[str]):
    """Register a view at /api/v1<path> and the legacy /api<path>."""

    def wrap(view):
        app.add_url_rule(f"/api/v1{path}", view.__name__, view, methods=methods)
        app.add_url_rule(f"/api{path}", f"legacy_{view.__name__}", view, methods=methods)
        return view

    return wrap


class ApiError(Exception):
    """An error whose message is safe to return to the caller."""

    def __init__(self, code: int, message: str, status: int = 400, data=None):
        super().__init__(message)
        self.code, self.message, self.status, self.data = code, message, status, data


def envelope(success: bool, code: int, message: str, data=None, status: int = 200):
    return Response(
        json.dumps({"success": success, "code": code, "message": message, "data": data}),
        status=status,
        mimetype="application/json",
    )


def ok(data=None, message: str = "OK"):
    return envelope(True, 0, message, data)


def sdk_json(result):
    """Pass an SDK JSON string through untouched."""
    raw = result if isinstance(result, (bytes, bytearray)) else str(result).encode()
    return Response(raw, mimetype="application/json")


def _body() -> dict:
    data = http_body.parse_body()
    return data if isinstance(data, dict) else {}


def _image(body: dict) -> str:
    image = body.get("image")
    if not image:
        raise ApiError(-1, "image is required (base64 in JSON, or a file in form-data)")
    return image


def _number(body: dict, key: str, default: float) -> float:
    try:
        return float(body.get(key, default))
    except (TypeError, ValueError):
        raise ApiError(-1, f"{key} must be a number") from None


# ---------------------------------------------------------------- licensing


def activate_checked(license_path: str) -> int:
    """Activate both SDKs. The combined demo requires both features to be licensed."""
    sdk.activate(license_path)
    status = sdk.get_license_status()
    return 0 if (status.get("recognition") and status.get("liveness")) else -1


def require_recognition() -> None:
    if not sdk.recognition_license_status().get("recognition"):
        raise ApiError(
            -3,
            "This license does not include face recognition",
            403,
            {"license": sdk.get_license_status()},
        )


def require_liveness() -> None:
    if not sdk.liveness_license_status().get("liveness"):
        raise ApiError(
            -3,
            "This license does not include liveness detection",
            403,
            {"license": sdk.get_license_status()},
        )


@app.after_request
def cors(resp):
    resp.headers.setdefault("Access-Control-Allow-Origin", "*")
    resp.headers.setdefault("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
    resp.headers.setdefault("Access-Control-Allow-Headers", "Content-Type")
    return resp


@app.route("/api/<path:_unused>", methods=["OPTIONS"])
@app.route("/api/v1/<path:_unused>", methods=["OPTIONS"])
def options(_unused):
    return Response(status=204)


# ---------------------------------------------------------------- system


@route("/health", ["GET"])
def health():
    return ok({"status": "ok", "product": "FaceRecognitionLiveness", "api_version": API_VERSION})


@route("/machinecode", ["GET"])
def machinecode():
    return ok({"machinecode": sdk.get_machine_code()})


@route("/licenseStatus", ["GET"])
def license_status():
    return ok(sdk.get_license_status())


@route("/backend", ["GET"])
def backend():
    name = sdk.backend() or "cpu"
    return ok(
        {
            "product": "FaceRecognitionLivenessSDK",
            "sdk_version": API_VERSION,
            "backend": name,
            "lib_dir": f"libs/{name}",
        }
    )


@route("/activate", ["POST"])
def activate():
    raw = http_body.activate_license_bytes()
    if not raw:
        raise ApiError(-1, "Empty license")
    path = license_ux.save_license(ROOT, raw)
    res = activate_checked(str(path))
    mc = sdk.get_machine_code()
    status = sdk.get_license_status()
    if res != 0:
        return envelope(
            False,
            -1,
            "This combined demo requires a 2+ license with both recognition and liveness",
            {"activated": False, "machinecode": mc, "license": status},
        )
    initialized = sdk.init_sdk()
    if any(initialized.get(name) != 0 for name in ("recognition", "liveness")):
        return envelope(
            False,
            -1,
            "License accepted, but both SDKs must initialize for this combined demo",
            {
                "activated": True,
                "machinecode": mc,
                "license": status,
                "initialized": initialized,
            },
            500,
        )
    return ok({"activated": True, "machinecode": mc, "license": status}, "Activated")


# ---------------------------------------------------------------- recognition


@route("/detect", ["POST"])
def detect():
    require_recognition()
    body = _body()
    return sdk_json(sdk.detect(_image(body), bool(body.get("crop_image", False))))


@route("/quality", ["POST"])
def quality():
    require_recognition()
    body = _body()
    return sdk_json(sdk.quality(_image(body), bool(body.get("crop_image", False))))


@route("/match", ["POST"])
def match():
    require_recognition()
    body = _body()
    image1, image2 = body.get("image1"), body.get("image2")
    if not image1 or not image2:
        raise ApiError(-1, "image1 and image2 are required")
    return sdk_json(sdk.match(image1, image2, bool(body.get("crop_image", False))))


@route("/feature", ["POST"])
def feature():
    require_recognition()
    return sdk_json(sdk.feature(_image(_body())))


@route("/similarity", ["POST"])
def similarity():
    require_recognition()
    body = _body()
    f1, f2 = body.get("feature1"), body.get("feature2")
    if not f1 or not f2:
        raise ApiError(-1, "feature1 and feature2 are required")
    return sdk_json(sdk.similarity(f1, f2))


# ---------------------------------------------------------------- liveness


@route("/liveness", ["POST"])
def liveness():
    require_liveness()
    try:
        return sdk_json(sdk.liveness(_image(_body())))
    except ValueError as ex:
        raise ApiError(-19, str(ex) or "Image not suitable") from None


@route("/check_liveness", ["POST"])
def check_liveness():
    return liveness()


@route("/deepfake", ["POST"])
def deepfake():
    require_liveness()
    try:
        return sdk_json(sdk.deepfake(_image(_body())))
    except ValueError as ex:
        raise ApiError(-19, str(ex) or "Image not suitable") from None


@route("/liveness_deepfake", ["POST"])
def liveness_deepfake():
    require_liveness()
    try:
        return sdk_json(sdk.liveness_deepfake(_image(_body())))
    except ValueError as ex:
        raise ApiError(-19, str(ex) or "Image not suitable") from None


# ---------------------------------------------------------------- liveness sessions
#
# The browser asks for a check, runs exactly the one it is given, and sends the result
# back. The verdict is decided here, from the frames, not in the page.


@route("/liveness/session", ["POST"])
def liveness_session_create():
    require_liveness()
    body = _body()
    try:
        session = sessions.create(body.get("mode"))
    except liveness_session.SessionError as ex:
        raise ApiError(ex.code, ex.message, ex.status) from None
    return ok(session.issue_payload(), "Session issued")


@app.post("/api/v1/liveness/session/<session_id>/verify")
@app.post("/api/liveness/session/<session_id>/verify")
def liveness_session_verify(session_id: str):
    """Redeem a session and decide the verdict.

    The decision comes from the video: passive liveness on frame 0, then tracking, then
    the movement checked against the issued scenario. The video is either a stored
    ``recordingId`` or, as multipart/form-data, a ``video`` file sent with this request.
    An inline video is analysed and deleted; nothing is kept.

    With neither, the server falls back to the frames the page captured. That is weaker —
    it cannot tell whether the movement between those frames ever happened — so it is
    only for callers that have no video to give.
    """
    require_liveness()
    body = _body()
    recording_id = body.get("recordingId")
    upload = request.files.get("video")
    try:
        if upload is not None:
            verdict = _verify_inline_video(session_id, body, upload)
        elif recording_id:
            path = _recording_video(str(recording_id))
            if path is None:
                raise ApiError(-1, "That recording is not on this server", 404)
            verdict = sessions.verify_video(
                session_id, body.get("nonce"), body.get("result") or {}, path
            )
        else:
            verdict = sessions.verify(
                session_id,
                body.get("nonce"),
                body.get("result") or {},
                body.get("captures") or {},
            )
    except liveness_session.SessionError as ex:
        raise ApiError(ex.code, ex.message, ex.status) from None
    return ok(verdict, "Verified" if verdict["passed"] else "Rejected")


def _verify_inline_video(session_id: str, body: dict, upload) -> dict:
    name = (upload.filename or "").lower()
    suffix = ".mp4" if name.endswith(".mp4") or "mp4" in (upload.mimetype or "") else ".webm"
    fd, path = tempfile.mkstemp(prefix="liveness-", suffix=suffix, dir=SCRATCH_DIR)
    try:
        with os.fdopen(fd, "wb") as out:
            shutil.copyfileobj(upload.stream, out)
        if os.path.getsize(path) == 0:
            raise ApiError(-1, "The video is empty", 400)
        return sessions.verify_video(session_id, body.get("nonce"), body.get("result") or {}, path)
    finally:
        try:
            os.unlink(path)
        except OSError:
            log.warning("could not delete the inline video %s", path)


# ---------------------------------------------------------------- recordings
#
# Replaces the upload half of the demo's Node server. Files are written under
# RECORDINGS_DIR and are never served back: they hold biometric data.

_ID_RE = re.compile(r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{6}$")
_EXT = {"webm": ".webm", "mp4": ".mp4"}


def _recording_id() -> str:
    return f"{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"


def _recording_path(rec_id: str, suffix: str) -> Path:
    if not _ID_RE.match(rec_id or ""):
        raise ApiError(-1, "Invalid recording id", 400)
    return RECORDINGS_DIR / f"{rec_id}{suffix}"


def _recording_video(rec_id: str) -> Path | None:
    """The stored video for this id, whichever container the browser produced."""
    for suffix in _EXT.values():
        path = _recording_path(rec_id, suffix)
        if path.is_file():
            return path
    return None


@route("/recordings", ["POST"])
def recording_create():
    if not RECORDINGS_ENABLED:
        raise ApiError(-4, "Recording storage is disabled on this server", 403)
    rec_id = _recording_id()
    ext = _EXT.get((request.args.get("ext") or "").lower())
    RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
    if ext:
        data = request.get_data(cache=False)
        if data:
            _recording_path(rec_id, ext).write_bytes(data)
    return ok({"id": rec_id}, "Stored")


@app.post("/api/v1/recordings/<rec_id>/meta")
@app.post("/api/recordings/<rec_id>/meta")
def recording_meta(rec_id: str):
    if not RECORDINGS_ENABLED:
        raise ApiError(-4, "Recording storage is disabled on this server", 403)
    RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
    _recording_path(rec_id, ".json").write_text(
        json.dumps(_body(), ensure_ascii=False), encoding="utf-8"
    )
    return ok({"id": rec_id}, "Stored")


# ---------------------------------------------------------------- static demo


@app.get("/")
def demo_index():
    # Do not cache the shell: it must pick up JS/CSS path changes immediately.
    return send_from_directory(DEMO_DIR, "index.html", max_age=0)


@app.get("/<path:asset>")
def demo_asset(asset: str):
    """Serve the demo page's own files only; the API owns every /api path."""
    if asset.startswith("api/"):
        raise ApiError(-10, "Not found", 404)
    target = (DEMO_DIR / asset).resolve()
    if not target.is_file() or DEMO_DIR not in target.parents and target.parent != DEMO_DIR:
        raise ApiError(-10, "Not found", 404)
    # Models and WASM are tens of MB; cache them so a second visit (or Start after
    # preload) does not re-download over the TLS development server.
    max_age = 86400 if asset.startswith(("models/", "ort/", "js/", "style.css")) else 0
    return send_from_directory(DEMO_DIR, asset, max_age=max_age)


@app.after_request
def isolation_headers(resp):
    """ONNX Runtime Web only gets several threads on a cross-origin-isolated page.

    Without these it still runs, on one thread, about four times slower.
    """
    resp.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    resp.headers.setdefault("Cross-Origin-Embedder-Policy", "require-corp")
    resp.headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
    return resp


# ---------------------------------------------------------------- errors


@app.errorhandler(ApiError)
def api_error(ex: ApiError):
    return envelope(False, ex.code, ex.message, ex.data, ex.status)


@app.errorhandler(HTTPException)
def http_error(ex: HTTPException):
    if ex.code == 404:
        return envelope(False, -10, "Not found", None, 404)
    return envelope(False, -19, ex.description or str(ex), None, ex.code or 500)


@app.errorhandler(Exception)
def unhandled(ex: Exception):
    if isinstance(ex, HTTPException):
        return http_error(ex)
    log.exception("unhandled error")
    return envelope(False, -19, str(ex), None, 500)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    port = int(os.environ.get("PORT", os.environ.get("FACESDK_PORT", "8094")))
    host = os.environ.get("FACESDK_BIND_HOST", "0.0.0.0")
    https_enabled = os.environ.get("FACESDK_HTTPS", "1") not in {"0", "false", "False", ""}
    ssl_cert = os.environ.get("FACESDK_SSL_CERT", "").strip()
    ssl_key = os.environ.get("FACESDK_SSL_KEY", "").strip()
    scheme = "https" if https_enabled else "http"
    license_ux.bootstrap(
        ROOT,
        get_machine_code=sdk.get_machine_code,
        activate=activate_checked,
        init_sdk=lambda: 0 if all(v == 0 for v in sdk.init_sdk().values()) else -1,
    )
    status = sdk.get_license_status()
    # Load the models now, so the first check is not the one that pays for it: a cold
    # liveness call costs about 1.3 s against 0.2 s warm.
    if status.get("recognition") and status.get("liveness"):
        sdk.warm_up()
    # flush: serve() blocks forever below, so an unflushed banner would never reach a
    # redirected log or a piped terminal.
    banner = [
        f"Face Recognition + Liveness demo {API_VERSION} on {scheme}://{host}:{port}",
        f"  recognition: {'ready' if status.get('recognition') else 'not licensed'}",
        f"  liveness   : {'ready' if status.get('liveness') else 'not licensed'}",
        f"  demo page  : {scheme}://{host}:{port}/",
    ]
    if https_enabled:
        if ssl_cert and ssl_key:
            banner.append(f"  tls        : cert={ssl_cert} key={ssl_key}")
        else:
            banner.append("  tls        : adhoc self-signed certificate")
    # Only one copy of a shared library can live in a process, so say which one won.
    # Silence here would make a version mismatch look like a mysterious SDK failure.
    for entry in getattr(sdk, "CONFLICTS", []):
        banner.append(
            f"  note       : both SDKs ship {entry['name']}; using the {entry['from']} copy "
            f"(recognition={entry.get('recognition_version')}, "
            f"liveness={entry.get('liveness_version')})"
        )
    print("\n".join(banner), flush=True)
    if https_enabled:
        ssl_context: str | tuple[str, str] = (
            (ssl_cert, ssl_key) if ssl_cert and ssl_key else "adhoc"
        )
        print("HTTPS enabled; using Flask's server because waitress does not terminate TLS.", flush=True)
        app.run(host=host, port=port, threaded=True, ssl_context=ssl_context)
        return
    try:
        from waitress import serve
    except ImportError:
        print("WARNING: waitress is not installed; using Flask's development server.")
        app.run(host=host, port=port, threaded=True)
        return
    serve(app, host=host, port=port, threads=int(os.environ.get("FACESDK_THREADS", "8")))


if __name__ == "__main__":
    main()
