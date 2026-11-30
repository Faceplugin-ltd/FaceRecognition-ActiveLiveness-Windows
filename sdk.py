"""ctypes bindings to both native SDKs (Windows).

This app drives two separate native libraries in one process:

    libs/recognition/cpu/FaceRecognitionSDK.dll   detect, quality, match, feature, tracker
    libs/liveness/cpu/FaceLivenessSDK.dll         passive liveness

Two things have to be got right to run them together.

**Identical symbol names.** Both export ``FaceSDK_initSDK``, ``FaceSDK_activate``,
``FaceSDK_getMachineCode`` and friends. That is safe here because every call goes
through the handle of the library it belongs to, and neither leaks its exports into the
global namespace where the other could pick them up. Never call these through a bare
symbol lookup.

**Shared dependencies.** Both SDKs ship their own ``facerec`` and ``onnxruntime``, but
the loader keys a library by its base name, so only one copy of each can exist in a
process and the first one loaded serves both. The versions are *not* the same —
recognition currently carries onnxruntime 1.24, liveness carries 1.18 — and the newer
SDK fails outright against the older runtime ("The requested API version [23] is not
available"). :func:`shared_dependencies` therefore picks the newer copy of each and
loads it before either SDK; ONNX Runtime keeps its C API backward compatible, so the
SDK built against the older one still works against the newer runtime. ``CONFLICTS``
lists the ones where the two SDKs disagreed, for the startup banner.

Each library keeps its own license state, so ``activate()`` feeds the same key to both
and reports what each one accepted. A level 2+ key licenses both; a recognition-only or
liveness-only key leaves the other side unlicensed, which the API surfaces per feature
rather than failing outright.

Public surface is the union of the two source apps' ``sdk.py``, with the recognition
side keeping its original names and the liveness side exposing :func:`liveness`.
"""

from __future__ import annotations

import base64
import ctypes
import io
import json
import os
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LIBS = ROOT / "libs"
RECOGNITION_LIB = LIBS / "recognition" / "cpu"
LIVENESS_LIB = LIBS / "liveness" / "cpu"
RECOGNITION_DLL = RECOGNITION_LIB / "FaceRecognitionSDK.dll"
LIVENESS_DLL = LIVENESS_LIB / "FaceLivenessSDK.dll"

# Both runtimes resolve data files (packs, models) relative to the working directory.
os.chdir(ROOT)

# idliveface/OpenVINO can access-violate on a cold LoadLibrary; keep OpenMP modest and
# the compiled-kernel cache local. Must be set before either library is loaded.
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault(
    "OV_CACHE_DIR", str(Path(os.environ.get("TEMP", str(ROOT))) / "faceplugin-ov-cache")
)


def _missing(path: Path, where: str) -> None:
    print(
        f"ERROR: missing {path.relative_to(ROOT)}\n"
        f"Download the Windows runtime into .\\{where}\\.",
        file=sys.stderr,
    )
    raise SystemExit(1)


if not RECOGNITION_DLL.is_file():
    _missing(RECOGNITION_DLL, "libs\\recognition\\cpu")
if not LIVENESS_DLL.is_file():
    _missing(LIVENESS_DLL, "libs\\liveness\\cpu")

# Each SDK ships its own copy of shared dependencies (onnxruntime, the MSVC runtime,
# facerec). Both directories go on PATH so either can resolve its own, and
# add_dll_directory covers the loader when PATH is not consulted.
for _dir in (RECOGNITION_LIB, LIVENESS_LIB):
    os.environ["PATH"] = str(_dir) + os.pathsep + os.environ.get("PATH", "")
    if hasattr(os, "add_dll_directory"):
        os.add_dll_directory(str(_dir))

_LOADER = ctypes.WinDLL
_SHARED_GLOB = "*.dll"


def _dll_version(path: Path):
    """The file's version resource as a tuple, or None when it has none."""
    from ctypes import wintypes

    text = str(path)
    size = ctypes.windll.version.GetFileVersionInfoSizeW(text, None)
    if not size:
        return None
    buf = ctypes.create_string_buffer(size)
    if not ctypes.windll.version.GetFileVersionInfoW(text, 0, size, buf):
        return None
    block, length = ctypes.c_void_p(), wintypes.UINT()
    if not ctypes.windll.version.VerQueryValueW(
        buf, "\\", ctypes.byref(block), ctypes.byref(length)
    ):
        return None

    class _FixedFileInfo(ctypes.Structure):
        _fields_ = [
            ("dwSignature", wintypes.DWORD),
            ("dwStrucVersion", wintypes.DWORD),
            ("dwFileVersionMS", wintypes.DWORD),
            ("dwFileVersionLS", wintypes.DWORD),
        ]

    info = ctypes.cast(block, ctypes.POINTER(_FixedFileInfo)).contents
    return (
        info.dwFileVersionMS >> 16,
        info.dwFileVersionMS & 0xFFFF,
        info.dwFileVersionLS >> 16,
        info.dwFileVersionLS & 0xFFFF,
    )



def shared_dependencies() -> list[dict]:
    """Libraries both SDKs ship, and which copy this process will actually use.

    The loader keys a loaded library by its base name, so only ONE copy of a shared
    dependency can exist per process: whichever is loaded first serves both SDKs. The
    two SDKs do not ship the same versions — recognition currently carries
    onnxruntime 1.24 while liveness carries 1.18 — and the newer SDK fails outright
    against the older runtime ("The requested API version [23] is not available").

    So the newer copy is chosen and loaded first, before either SDK. ONNX Runtime keeps
    its C API backward compatible, so the SDK built against the older one still works
    against the newer runtime; the reverse does not hold.
    """
    try:
        rec = {p.name: p for p in RECOGNITION_LIB.glob(_SHARED_GLOB)}
        liv = {p.name: p for p in LIVENESS_LIB.glob(_SHARED_GLOB)}
    except OSError:
        return []
    out = []
    for name in sorted(set(rec) & set(liv)):
        a, b = rec[name], liv[name]
        try:
            identical = a.read_bytes() == b.read_bytes()
        except OSError:
            identical = False
        if identical:
            out.append({"name": name, "path": a, "identical": True, "from": "recognition"})
            continue
        va, vb = _dll_version(a), _dll_version(b)
        # On a tie, or when neither declares a version, prefer recognition: it is the
        # SDK that has so far shipped the newer dependencies.
        pick_rec = va is None or vb is None or va >= vb
        out.append(
            {
                "name": name,
                "path": a if pick_rec else b,
                "identical": False,
                "from": "recognition" if pick_rec else "liveness",
                "recognition_version": va,
                "liveness_version": vb,
            }
        )
    return out


def _preload_shared() -> list[dict]:
    """Load the chosen copy of every shared dependency before either SDK."""
    chosen = shared_dependencies()
    for entry in chosen:
        try:
            _LOADER(str(entry["path"]))
            entry["loaded"] = True
        except OSError as ex:
            # Not fatal: some of these are pulled in by the SDK itself, and a few are
            # not loadable on their own. The SDK load below is what really matters.
            entry["loaded"] = False
            entry["error"] = str(ex)
    return chosen


PRELOADED = _preload_shared()
CONFLICTS = [e for e in PRELOADED if not e["identical"]]

_rec = _LOADER(str(RECOGNITION_DLL))
_liv = _LOADER(str(LIVENESS_DLL))


def _bind(lib, name, restype, argtypes, required=True):
    """Bind one export on one library handle. Returns None when optional and absent."""
    fn = getattr(lib, name, None)
    if fn is None:
        if required:
            raise AttributeError(f"{name} is missing from {lib._name}")
        return None
    fn.restype = restype
    fn.argtypes = argtypes
    return fn


c_int, c_float, c_char_p, c_bool = ctypes.c_int, ctypes.c_float, ctypes.c_char_p, ctypes.c_bool

# ---- recognition ----------------------------------------------------------------
_rec_init = _bind(_rec, "FaceSDK_initSDK", c_int, [])
_rec_activate = _bind(_rec, "FaceSDK_activate", c_int, [c_char_p])
_rec_machine_code = _bind(_rec, "FaceSDK_getMachineCode", c_int, [c_char_p])
_rec_license_status = _bind(_rec, "FaceSDK_getLicenseStatus", c_int, [c_char_p], required=False)
_rec_detect = _bind(_rec, "FaceSDK_detect", c_int, [c_char_p, c_char_p, c_bool])
# Narrower than detect(): pose, age, gender, emotion, glasses, mask and the eyes, and
# no quality/blur/noise/glare/lighting. Measured at 84 ms against detect()'s 270 ms on
# the same frame, with identical eye values, which is what the blink check needs.
_rec_face_attribute = _bind(
    _rec, "FaceSDK_face_attribute", c_int, [c_char_p, c_char_p, c_bool], required=False
)
_rec_quality = _bind(_rec, "FaceSDK_quality", c_int, [c_char_p, c_char_p, c_bool])
_rec_match = _bind(_rec, "FaceSDK_match", c_int, [c_char_p, c_char_p, c_char_p, c_bool])
_rec_feature = _bind(_rec, "FaceSDK_getFeature", c_int, [c_char_p, c_char_p])
_rec_similarity = _bind(_rec, "FaceSDK_getSimilarity", c_float, [c_char_p, c_char_p, c_int])

# Realtime tracker (VideoWorker). Used to follow one face across a recorded video and
# read its pose per frame, which is how a submitted video is checked against the
# scenario the server issued. Optional: older runtimes do not export it.
_vw_start = _bind(_rec, "FaceSDK_vw_start", c_int, [c_float], required=False)
_vw_stop = _bind(_rec, "FaceSDK_vw_stop", c_int, [], required=False)
_vw_set_database = _bind(_rec, "FaceSDK_vw_set_database", c_int, [c_char_p], required=False)
_vw_add_frame = _bind(_rec, "FaceSDK_vw_add_frame", c_int, [c_char_p, c_char_p], required=False)
_vw_poll_events = _bind(_rec, "FaceSDK_vw_poll_events", c_int, [c_char_p], required=False)

# ---- liveness -------------------------------------------------------------------
_liv_init = _bind(_liv, "FaceSDK_initSDK", c_int, [])
_liv_activate = _bind(_liv, "FaceSDK_activate", c_int, [c_char_p])
_liv_machine_code = _bind(_liv, "FaceSDK_getMachineCode", c_int, [c_char_p])
_liv_license_status = _bind(_liv, "FaceSDK_getLicenseStatus", c_int, [c_char_p], required=False)
_liv_all = _bind(_liv, "FaceSDK_liveness_all", c_int, [c_char_p, c_int, c_char_p])

_MC_BUF = 768
_STATUS_BUF = 512
_OUT_MIN = 1_000_000
_OUT_MAX = 16 * 1024 * 1024
_LIVENESS_OUT = 2 * 1024 * 1024
_MAX_IMG = 8 * 1024 * 1024
_EVENTS_BUF = 8 * 1024 * 1024

HAS_LIVENESS = _liv_all is not None
HAS_TRACKER = all(
    fn is not None
    for fn in (_vw_start, _vw_stop, _vw_set_database, _vw_add_frame, _vw_poll_events)
)


def _b(v) -> bytes:
    if v is None:
        raise ValueError("required")
    if isinstance(v, bytes):
        return v
    return str(v).encode("utf-8")


def _out(*parts: bytes):
    n = min(max(_OUT_MIN, sum(len(p) for p in parts) * 2 + 262144), _OUT_MAX)
    return ctypes.create_string_buffer(n)


def _strip(raw: bytes) -> bytes:
    text = raw.decode("utf-8", errors="ignore").strip()
    if text.startswith("data:") and "base64," in text:
        text = text.split("base64,", 1)[1]
    return text.encode("utf-8")


def _fit_b64(image_b64: str, max_bytes: int = _MAX_IMG) -> bytes:
    """Base64 image, re-encoded smaller only if it exceeds the native input limit."""
    raw = _strip(_b(image_b64))
    if len(raw) <= max_bytes:
        return raw
    from PIL import Image

    data = base64.b64decode(raw, validate=False)
    img = Image.open(io.BytesIO(data))
    img.load()
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    quality, scale, last = 85, 1.0, raw
    try:
        resample = Image.Resampling.LANCZOS
    except AttributeError:
        resample = Image.LANCZOS
    for _ in range(12):
        cand = img
        if scale < 1.0:
            cand = img.resize(
                (max(1, int(img.width * scale)), max(1, int(img.height * scale))), resample
            )
        buf = io.BytesIO()
        cand.save(buf, format="JPEG", quality=quality, optimize=True)
        last = base64.b64encode(buf.getvalue())
        if len(last) <= max_bytes:
            return last
        if quality > 40:
            quality -= 10
        else:
            scale *= 0.75
            quality = 75
    return last


def _jpeg_bytes(image_b64: str) -> bytes:
    """Raw JPEG bytes for the liveness entry point, which takes bytes and not base64."""
    if image_b64 is None or not str(image_b64).strip():
        raise ValueError("Image not suitable")
    try:
        text = str(image_b64).strip()
        if text.startswith("data:") and "base64," in text:
            text = text.split("base64,", 1)[1]
        data = base64.b64decode(text, validate=False)
        if not data:
            raise ValueError("Image not suitable")
        if len(data) <= _MAX_IMG and data[:2] == b"\xff\xd8":
            return data
        from PIL import Image

        img = Image.open(io.BytesIO(data))
        img.load()
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=90)
        out = buf.getvalue()
        while len(out) > _MAX_IMG and img.width > 32:
            img = img.resize((max(1, int(img.width * 0.75)), max(1, int(img.height * 0.75))))
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=80)
            out = buf.getvalue()
        return out
    except ValueError as ex:
        if str(ex).strip() == "Image not suitable":
            raise
        raise ValueError("Image not suitable") from ex
    except Exception as ex:  # noqa: BLE001
        raise ValueError("Image not suitable") from ex


def backend() -> str:
    return "cpu"


# ---------------------------------------------------------------- license / init

_LICENSE_FALLBACK = {
    "licensed": False,
    "level": -1,
    "levelName": "None",
    "recognition": False,
    "liveness": False,
    "label": "Not licensed",
}


def _status_of(fn) -> dict:
    if fn is None:
        return dict(_LICENSE_FALLBACK)
    buf = ctypes.create_string_buffer(_STATUS_BUF)
    if int(fn(buf)) != 0:
        return dict(_LICENSE_FALLBACK)
    try:
        data = json.loads(buf.value.decode("utf-8", errors="replace") or "{}")
        return data if isinstance(data, dict) else dict(_LICENSE_FALLBACK)
    except Exception:  # noqa: BLE001
        return dict(_LICENSE_FALLBACK)


def get_machine_code() -> str:
    """Machine code for licensing. Both SDKs fingerprint the same machine."""
    buf = ctypes.create_string_buffer(_MC_BUF)
    _rec_machine_code(buf)
    code = buf.value.decode("utf-8", errors="replace")
    if code:
        return code
    buf = ctypes.create_string_buffer(_MC_BUF)
    _liv_machine_code(buf)
    return buf.value.decode("utf-8", errors="replace")


def recognition_license_status() -> dict:
    return _status_of(_rec_license_status)


def liveness_license_status() -> dict:
    return _status_of(_liv_license_status)


def get_license_status() -> dict:
    """Combined view: each feature bit is true when *its own* SDK granted it."""
    rec = recognition_license_status()
    liv = liveness_license_status()
    best = rec if rec.get("licensed") else liv
    return {
        **best,
        "licensed": bool(rec.get("licensed") or liv.get("licensed")),
        "recognition": bool(rec.get("recognition")),
        "liveness": bool(liv.get("liveness")),
        "sdks": {"recognition": rec, "liveness": liv},
    }


def activate(license_path: str) -> dict:
    """Feed one key to both SDKs. Returns each one's return code.

    Neither code is fatal on its own: a recognition-only key is still useful for the
    recognition API, and a liveness-only key is still enough for the demo.
    """
    key = _b(license_path)
    return {
        "recognition": int(_rec_activate(key)),
        "liveness": int(_liv_activate(key)),
    }


def init_sdk() -> dict:
    """Initialise each SDK that its own license actually permits."""
    out = {"recognition": -1, "liveness": -1}
    if recognition_license_status().get("recognition"):
        out["recognition"] = int(_rec_init())
    if liveness_license_status().get("liveness"):
        out["liveness"] = int(_liv_init())
    return out


# ---------------------------------------------------------------- recognition


def detect(image: str, crop_image: bool = False) -> str:
    image_b = _fit_b64(image)
    out = _out(image_b)
    _rec_detect(image_b, out, bool(crop_image))
    return out.value.decode("utf-8", errors="replace")


def face_attribute(image: str, crop_image: bool = False) -> str:
    """Face attributes without the quality models. Falls back to detect() if absent.

    Used by the video analysis for the blink, where only the eyes matter and detect()'s
    full attribute sweep is three times the work.
    """
    if _rec_face_attribute is None:
        return detect(image, crop_image)
    image_b = _fit_b64(image)
    out = _out(image_b)
    _rec_face_attribute(image_b, out, bool(crop_image))
    return out.value.decode("utf-8", errors="replace")


def quality(image: str, crop_image: bool = False) -> str:
    image_b = _fit_b64(image)
    out = _out(image_b)
    _rec_quality(image_b, out, bool(crop_image))
    return out.value.decode("utf-8", errors="replace")


def match(image1: str, image2: str, crop_image: bool = False) -> str:
    a = _fit_b64(image1, _MAX_IMG // 2)
    b = _fit_b64(image2, _MAX_IMG // 2)
    out = _out(a, b)
    _rec_match(a, b, out, bool(crop_image))
    return out.value.decode("utf-8", errors="replace")


def feature(image: str) -> str:
    image_b = _fit_b64(image)
    out = _out(image_b)
    _rec_feature(image_b, out)
    return out.value.decode("utf-8", errors="replace")


def similarity_raw(raw1: bytes, raw2: bytes) -> float:
    """Similarity of two already-decoded feature buffers (-1.0 if incompatible)."""
    if len(raw1) != len(raw2) or not raw1:
        return -1.0
    return float(_rec_similarity(raw1, raw2, len(raw1)))


def similarity(feature1: str, feature2: str) -> str:
    try:
        a = base64.b64decode(_strip(_b(feature1)), validate=False)
        b = base64.b64decode(_strip(_b(feature2)), validate=False)
    except Exception:  # noqa: BLE001
        return json.dumps({"status": -1, "message": "invalid feature", "data": None})
    score = similarity_raw(a, b)
    return json.dumps({"status": 0, "message": "COMPLETED", "data": {"similarity": score}})


def features_from_image(image: str) -> list[dict]:
    """Every face in the image with its feature, region and landmarks.

    Raises ValueError("no face") when the image has no usable face.
    """
    payload = json.loads(feature(image) or "{}")
    faces: list[dict] = []
    for result in payload.get("results") or []:
        for item in (result or {}).get("features") or []:
            feat = (item or {}).get("feature")
            if feat:
                faces.append(
                    {
                        "feature": str(feat),
                        "face_region": item.get("faceRegion"),
                        "face_points": item.get("facePoints"),
                    }
                )
    if not faces:
        raise ValueError("no face")
    return faces


def quality_faces(image: str) -> list[dict]:
    """Per-face quality attributes (empty list on failure)."""
    try:
        payload = json.loads(quality(image) or "{}")
    except ValueError:
        return []
    data = payload.get("data")
    return [face for face in data if isinstance(face, dict)] if isinstance(data, list) else []


# ---------------------------------------------------------------- tracker
#
# One tracking session at a time: the engine keeps the state, so a video being analysed
# must not have another interleaved with it.

_tracker_lock = threading.Lock()
_events_out = ctypes.create_string_buffer(_EVENTS_BUF)


def vw_start(threshold: float = 0.67) -> int:
    """Open a tracking session. 0 on success."""
    if _vw_start is None:
        return 1
    return int(_vw_start(ctypes.c_float(float(threshold))))


def vw_stop() -> int:
    if _vw_stop is None:
        return 1
    return int(_vw_stop())


def vw_set_database(json_text: str) -> int:
    """Load the 1:N database: {"score_threshold", "people": [{"id", "feature"}]}."""
    if _vw_set_database is None:
        return 1
    return int(_vw_set_database(_b(json_text)))


def vw_add_frame(image: str) -> str:
    """Push one frame (base64 image). Returns the SDK status JSON."""
    if _vw_add_frame is None:
        return json.dumps({"status": -1, "message": "tracker not available"})
    image_b = _fit_b64(image)
    out = _out(image_b)
    _vw_add_frame(image_b, out)
    return out.value.decode("utf-8", errors="replace")


def vw_poll_events() -> str:
    """Events accumulated since the last poll: {"status", "message", "data": [...]}."""
    if _vw_poll_events is None:
        return json.dumps({"status": 0, "message": "COMPLETED", "data": []})
    _vw_poll_events(_events_out)
    return _events_out.value.decode("utf-8", errors="replace")


def tracker_session(threshold: float = 0.67):
    """Context manager holding the one tracking session, started and stopped cleanly."""
    from contextlib import contextmanager

    @contextmanager
    def _session():
        with _tracker_lock:
            if vw_start(threshold) != 0:
                raise RuntimeError("could not start the tracker")
            try:
                yield
            finally:
                vw_stop()

    return _session()


# ---------------------------------------------------------------- liveness

_liveness_lock = threading.Lock()


def liveness(image: str) -> str:
    """Passive liveness for one image. Returns the SDK's JSON verbatim."""
    if _liv_all is None:
        return json.dumps(
            {"status": -1, "message": "liveness is not available in this build", "data": None}
        )
    jpeg = _jpeg_bytes(image)
    out = ctypes.create_string_buffer(_LIVENESS_OUT)
    # The liveness runtime is not documented as thread-safe and the API server is
    # multi-threaded; one check at a time.
    with _liveness_lock:
        _liv_all(jpeg, len(jpeg), out)
    return out.value.decode("utf-8", errors="replace")


def warm_up() -> None:
    """Run each model once so the first real request does not pay for loading them.

    The runtimes load their graphs lazily: the first liveness call costs about 1.3 s
    against 0.2 s thereafter. A small blank image is enough — the cost is in bringing
    the models up, not in what they find.
    """
    import io as _io

    try:
        from PIL import Image

        buf = _io.BytesIO()
        Image.new("RGB", (128, 128), (128, 128, 128)).save(buf, format="JPEG", quality=80)
        blank = base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:  # noqa: BLE001
        return
    for call in (liveness, face_attribute, detect):
        try:
            call(blank)
        except Exception:  # noqa: BLE001
            pass


def liveness_faces(image: str) -> list[dict]:
    """Per-face liveness results, normalised to a list of dicts."""
    try:
        payload = json.loads(liveness(image) or "{}")
    except ValueError:
        return []
    data = payload.get("data")
    if isinstance(data, list):
        return [face for face in data if isinstance(face, dict)]
    return [data] if isinstance(data, dict) else []
