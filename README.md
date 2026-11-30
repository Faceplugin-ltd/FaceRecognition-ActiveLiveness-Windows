<div align="center">
<img alt="FacePlugin" src="https://raw.githubusercontent.com/Faceplugin-ltd/faceplugin-assets/main/brand/logo.png" width="400"/>
</div>

#### 🌐 Company Site - [Here](https://faceplugin.com) &emsp; 🤗 Hugging Face - [Here](https://huggingface.co/FacePlugin-Ltd) &emsp; 🛟 Help Center - [Here](https://doc.faceplugin.com) &emsp; 🐳 Docker Hub - [Here](https://hub.docker.com/r/faceplugin/face-recognition-liveness-sdk)

# Face Recognition SDK + Active Liveness Detection — Windows (On-Premise)

Fully offline **face recognition** and **active liveness detection** for Windows. The browser runs a
randomised challenge (head circle, blink), and the **server verifies it from the recorded video** with
the native SDKs — passive liveness, face tracking, then the movement itself. Includes **1:1 face verification**,
face detection and ICAO-style quality checks.

No cloud, no API keys, no biometric data leaving your machine. Built for **eKYC**, onboarding,
access control, attendance and identity verification.

**Anti-spoofing:** stops printed photos, phone and monitor replays, spliced video, person swaps and
forged browser results.

## Quick start

```bat
git clone https://github.com/Faceplugin-ltd/FaceRecognition-ActiveLiveness-Windows.git
cd FaceRecognition-ActiveLiveness-Windows

:: put both runtimes in libs\  (see "Get the runtime"), then
pip install -r requirements.txt
run.bat
:: open https://localhost:8094/  and run a liveness check
```

The API starts without a license. Copy the machine code it prints, [send it to us](#contact), then
activate. A **level 2+** key licenses recognition and liveness together.

## Features

| Feature | Endpoint |
| --- | --- |
| **Active liveness** — server-issued challenge, verified from the video | `POST /api/v1/liveness/session` → `.../verify` |
| **Passive liveness** — one photo, real or spoof | `POST /api/v1/liveness` |
| **1:1 face verification** (two photos) | `POST /api/v1/match` |
| Face detection — box, landmarks, pose, age, gender, emotion | `POST /api/v1/detect` |
| Face quality (ICAO-style) | `POST /api/v1/quality` |
| Face templates and similarity | `POST /api/v1/feature` · `POST /api/v1/similarity` |
| Health, machine code, activate, license | `GET /api/v1/health` · `/machinecode` · `/licenseStatus` · `POST /activate` |

Every route also answers without `/v1` (for example `/api/match`).

## How the active check works

1. **Server issues the challenge** — which steps, in which order, the head circle's start point and
   rotation, and the prompt delays, with a single-use nonce and an expiry.
2. **Browser runs it** on device with ONNX Runtime Web, at 10 fps.
3. **Only a local pass uploads the video.** A failed attempt is the user's to retry.
4. **Server decides from the video** — passive liveness on frame 0, then it tracks the face across
   every frame, then it checks the movement is the scenario it issued.

A page that merely claims it passed is rejected, and so is a replayed session, a reused nonce or an
expired one. A 13-second check is analysed in about **5 seconds** on CPU; the reply carries a
`timings` block per phase.

## Get the runtime

`libs\` is empty on GitHub because the native libraries and models are too large. This product needs
**both** runtimes, each in its own folder:

| Runtime | Download | Extract to |
| --- | --- | --- |
| Face Recognition — **Lite** (recommended) | [FaceRecognition-Windows releases](https://github.com/Faceplugin-ltd/FaceRecognition-Windows/releases/tag/latest) | `libs\recognition\cpu\` |
| Face Liveness Detection | [FaceLivenessDetection-Windows releases](https://github.com/Faceplugin-ltd/FaceLivenessDetection-Windows/releases/tag/latest) | `libs\liveness\cpu\` |

The recognition release holds two editions. **Take Lite** unless you already know you need Plus:
it is the standard engine, it is what this demo is tuned against, and both expose the same API and
the same file layout, so you can switch later without touching your integration. **Plus** is the
premium engine for higher-accuracy deployments.

Keep them separate — do not merge the folders. Both ship `facerec.dll` and `onnxruntime.dll` at
different versions, and `sdk.py` loads the newer of each before either SDK; the start-up banner says
which. See [libs/README.md](libs/README.md).

## Run

```bat
run.bat
```

Open **https://localhost:8094/**, or **https://&lt;your-ip&gt;:8094/** from a phone on the same
network, and accept the certificate warning. HTTPS is on by default because browsers only grant
camera access on `localhost` or over TLS.

| Variable | Default | Meaning |
| --- | --- | --- |
| `PORT` | `8094` | API and demo page |
| `FACESDK_HTTPS` | `1` | `0` serves plain HTTP |
| `FACESDK_SSL_CERT` / `FACESDK_SSL_KEY` | — | your certificate instead of the self-signed one |
| `FACESDK_BIND_HOST` | `0.0.0.0` | `127.0.0.1` for this machine only |
| `FACESDK_RECORDINGS` | `recordings\` | where check recordings are written |
| `FACESDK_RECORDINGS_ENABLED` | `1` | `0` turns off recording storage |

## Docker

```bash
docker pull faceplugin/face-recognition-liveness-sdk:latest
```

[hub.docker.com/r/faceplugin/face-recognition-liveness-sdk](https://hub.docker.com/r/faceplugin/face-recognition-liveness-sdk)

## API

```
POST /api/v1/liveness/session              {"mode":"circle"}  → plan, stepParams, nonce, expiry
POST /api/v1/recordings?ext=webm           the video as the raw body → {id}
POST /api/v1/liveness/session/<id>/verify  {nonce, result, recordingId} → verdict + video analysis

POST /api/v1/liveness     {"image":"<base64>"}
POST /api/v1/detect       {"image":"<base64>"}
POST /api/v1/quality      {"image":"<base64>"}
POST /api/v1/match        {"image1":"...","image2":"..."}
POST /api/v1/feature      {"image":"<base64>"}
POST /api/v1/similarity   {"feature1":"...","feature2":"..."}
```

`verify` answers `200` with `passed:false` for a failed check, and `403` wrong nonce / `404` unknown /
`409` already used / `410` expired for a session that cannot be redeemed. Sessions are single use.

**Postman:** import [`postman/FaceRecognitionLiveness-API.postman_collection.json`](postman/FaceRecognitionLiveness-API.postman_collection.json) —
the Liveness session folder runs the whole check in four requests. See [postman/README.md](postman/README.md).

## Integrating into your own app

`demo/` is plain HTML, CSS and JavaScript — no framework, no build step. Copy it and point
`data-api-base` on `<body>` at your server. The contract is three calls: issue a session, upload the
recording after a local pass, verify with the `recordingId` and show the **server's** verdict.
[`demo/js/liveness/server-session.js`](demo/js/liveness/server-session.js) is that whole client side
in about a hundred lines.

Python side: [`sdk.py`](sdk.py) binds both SDKs, [`liveness_session.py`](liveness_session.py) issues
and redeems sessions, and [`video_analysis.py`](video_analysis.py) is the video check.

```bat
python -m pytest tests/ -q
```

## Notes

- **Security.** The demo binds every interface and sends `Access-Control-Allow-Origin: *`, and
  `POST /activate` overwrites `license.txt` unauthenticated. Fine on your own machine; set
  `FACESDK_BIND_HOST=127.0.0.1` or use a reverse proxy before putting it anywhere shared.
- **Biometric data.** Recordings and enrolled faces are written locally, never served back, and are
  gitignored. Keep them only as long as you need them and get your users' consent.
- **Limits.** This cannot reliably stop a real-time deepfake through a virtual camera or a
  high-quality 3D mask; those need injection detection and device attestation.

## Products

| Product | Where |
| --- | --- |
| **FaceRecognition-ActiveLiveness-Windows** | this repo |
| FaceRecognition-ActiveLiveness-Docker (Linux) | [GitHub](https://github.com/Faceplugin-ltd/FaceRecognition-ActiveLiveness-Docker) · [Docker Hub](https://hub.docker.com/r/faceplugin/face-recognition-liveness-sdk) |
| Face Recognition — Windows · Docker | [GitHub](https://github.com/Faceplugin-ltd/FaceRecognition-Windows) · [Docker Hub](https://hub.docker.com/r/faceplugin/face-recognition) |
| Face Liveness Detection — Windows · Docker | [GitHub](https://github.com/Faceplugin-ltd/FaceLivenessDetection-Windows) · [Docker Hub](https://hub.docker.com/r/faceplugin/face-liveness) |
| Face Recognition + Liveness — Android | [GitHub](https://github.com/Faceplugin-ltd/FaceRecognition-LivenessDetection-Android) |
| Face Recognition + Liveness — iOS | [GitHub](https://github.com/Faceplugin-ltd/FaceRecognition-LivenessDetection-iOS) |

## Contact

<div align="left">
<a target="_blank" href="mailto:info@faceplugin.com"><img src="https://img.shields.io/badge/email-info@faceplugin.com-blue.svg?logo=gmail" alt="faceplugin.com"></a>&emsp;
<a target="_blank" href="https://t.me/FacePluginSupport"><img src="https://img.shields.io/badge/telegram-@FacePluginSupport-blue.svg?logo=telegram" alt="Telegram @FacePluginSupport"></a>&emsp;
<a target="_blank" href="https://wa.me/+14692784822"><img src="https://img.shields.io/badge/whatsapp-faceplugin-blue.svg?logo=whatsapp" alt="faceplugin.com"></a>
</div>
