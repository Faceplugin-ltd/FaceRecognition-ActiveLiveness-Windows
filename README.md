<div align="center">
<img alt="FacePlugin" src="https://raw.githubusercontent.com/Faceplugin-ltd/faceplugin-assets/main/brand/logo.png" width="400"/>
</div>

#### 🌐 Company Site - [Here](https://faceplugin.com)
#### 🤗 Hugging Face - [Here](https://huggingface.co/FacePlugin-Ltd)
#### 🛟 Help Center - [Here](https://doc.faceplugin.com)
#### 🐳 Docker Hub - [Here](https://hub.docker.com/r/faceplugin/face-recognition-liveness-sdk)

# FacePlugin Face Recognition + Active Liveness Detection — Windows (Fully On-Premise)

Jump: [Quick start](#quick-start) · [Get the runtime](#get-the-runtime) · [Start the API](#start-the-api) · [SDK License](#sdk-license) · [Active liveness check](#active-liveness-check) · [Try it](#try-it) · [Setup on your own app](#setup-on-your-own-app) · [About SDK](#about-sdk)

## Quick start

- [ ] Clone [FaceRecognition-ActiveLiveness-Windows](https://github.com/Faceplugin-ltd/FaceRecognition-ActiveLiveness-Windows)
- [ ] Download recognition `runtime.zip` and the liveness runtime into `libs\` — [Get the runtime](#get-the-runtime)
- [ ] `pip install -r requirements.txt` then `python app.py` — API and demo on **8094**
- [ ] Copy the machine code from the terminal (or `GET /api/v1/machinecode`)
- [ ] [Contact us](#contact) for a license key → paste it at the prompt, or `POST /api/v1/activate`
- [ ] Open **https://localhost:8094/** and run a check — [Active liveness check](#active-liveness-check)
- [ ] Try the API with Postman or curl — [Try it](#try-it)

For Docker, use [FaceRecognition-ActiveLiveness-Docker](https://github.com/Faceplugin-ltd/FaceRecognition-ActiveLiveness-Docker).

## Introduction

FacePlugin **Face Recognition + Active Liveness Detection for Windows** is a fully on-premise biometric engine for KYC, eKYC, onboarding, access control and identity verification. Its headline capability is **server-verified active liveness**: the browser performs a randomised challenge — circle your head, then blink — and the **server decides from the recorded video**, not from what the page claims happened. It also does **passive liveness** on a single photo, **1:1 face verification**, face detection (bounding box, landmarks, pose, attributes) and ICAO-style quality assessment.

This repository is **standalone**: clone it, drop the two runtimes into `libs\`, and run. No other FacePlugin repository is required.

All processing stays on your machine. **No** biometric data is sent to FacePlugin — built for banking, eKYC, and on-premise compliance workflows.

**Anti-spoofing**: stops printed photos, phone and monitor replays, spliced video, person swaps and forged browser results.

**Windows** product: native x64 runtimes, a local HTTPS API, and a static HTML demo page — no framework, no build step. **CPU-only**.

### Main Functionalities

| Feature | API |
| ------- | --- |
| **Active liveness** — server-issued challenge, verified from the recorded video | `POST /api/v1/liveness/session` · `POST /api/v1/liveness/session/{id}/verify` · [how it works](#active-liveness-check) |
| **Passive liveness** — one photo, real or spoof | `POST /api/v1/liveness` · `sdk.liveness` |
| **Deepfake** — whole frame; a face is not required. Fake when `fake_score` is strictly above 0.5 | `POST /api/v1/deepfake` · `sdk.deepfake` |
| **Liveness and deepfake** — liveness first, then deepfake. Outer `pass` is true only when liveness passes and `fake` is false. No face returns code 2 `NO_FACE` | `POST /api/v1/liveness_deepfake` · `sdk.liveness_deepfake` |
| **1:1 verification** (two images) | `POST /api/v1/match` · `sdk.match` |
| Face detection (bounding box, landmarks, pose, attributes) | `POST /api/v1/detect` · `sdk.detect` |
| Face attributes without the quality models (faster) | `sdk.face_attribute` |
| Face quality analysis (ICAO-style checks) | `POST /api/v1/quality` · `sdk.quality` |
| Face template extraction and similarity | `POST /api/v1/feature` · `POST /api/v1/similarity` |
| Health / machine code / activate / license | `GET /api/v1/health` · `GET /api/v1/machinecode` · `POST /api/v1/activate` · `GET /api/v1/licenseStatus` |

Every route also answers at the older path without `/v1` (for example `/api/match`), so existing integrations keep working.

### Product List

| Product | Repository |
| ------- | ---------- |
| **Face Recognition + Active Liveness — Windows** | **[FaceRecognition-ActiveLiveness-Windows](https://github.com/Faceplugin-ltd/FaceRecognition-ActiveLiveness-Windows)** **(this repo)** |
| Face Recognition + Active Liveness — Docker | [Docker Hub](https://hub.docker.com/r/faceplugin/face-recognition-liveness-sdk) · [FaceRecognition-ActiveLiveness-Docker](https://github.com/Faceplugin-ltd/FaceRecognition-ActiveLiveness-Docker) |
| Face Recognition — Windows | [FaceRecognition-Windows](https://github.com/Faceplugin-ltd/FaceRecognition-Windows) |
| Face Recognition — Docker | [Docker Hub](https://hub.docker.com/r/faceplugin/face-recognition) · [FaceRecognition-Docker](https://github.com/Faceplugin-ltd/FaceRecognition-Docker) |
| Face Liveness Detection — Windows | [FaceLivenessDetection-Windows](https://github.com/Faceplugin-ltd/FaceLivenessDetection-Windows) |
| Face Liveness Detection — Docker | [Docker Hub](https://hub.docker.com/r/faceplugin/face-liveness) · [FaceLivenessDetection-Docker](https://github.com/Faceplugin-ltd/FaceLivenessDetection-Docker) |

### Related products

On-device face recognition + liveness apps for mobile:

- **Android** — [FaceRecognition-LivenessDetection-Android](https://github.com/Faceplugin-ltd/FaceRecognition-LivenessDetection-Android)
- **iOS** — [FaceRecognition-LivenessDetection-iOS](https://github.com/Faceplugin-ltd/FaceRecognition-LivenessDetection-iOS)

## Before you start

| Step | What you need |
| ---- | ------------- |
| 1 | Windows 10/11 **x64**, Python 3.10+ |
| 2 | **Both** runtimes in `.\libs\` — see [Get the runtime](#get-the-runtime) |
| 3 | Start **without** a license, copy the machine code, send it to FacePlugin ([contact](#contact)), then activate |
| 4 | A webcam, and a browser on `localhost` or over HTTPS |

You do **not** need a license to start the API. Product endpoints unlock after you activate.

### System requirements

| Item | Minimum | Recommended |
| ---- | ------- | ----------- |
| CPU | 4 cores | 8 cores |
| RAM | 8 GB | 16 GB |
| Disk | 8 GB | 16 GB |
| OS | Windows 10 x64 | Windows 11 |
| Python | 3.10+ | 3.12 |
| Browser | Chrome, Edge or Firefox with a camera | — |

More CPU than the single-image products: this one analyses a whole video per check.

## Get the runtime

`libs\` is empty on GitHub because the native binaries and model files are too large. This product is **CPU-only**. Both SDK libraries and every model go in the same folder, `libs\cpu\`.

| Runtime | Download | Extract to |
| ------- | -------- | ---------- |
| Face Recognition | [FaceRecognition-Windows releases](https://github.com/Faceplugin-ltd/FaceRecognition-Windows/releases/tag/latest) — `runtime.zip` | `libs\cpu\` |
| Face Liveness Detection | [FaceLivenessDetection-Windows releases](https://github.com/Faceplugin-ltd/FaceLivenessDetection-Windows/releases/tag/latest) | `libs\cpu\` |

Download recognition `runtime.zip` and the liveness runtime. Extract both into `libs\cpu\` so the libraries and `fpmodels` sit together.

1. Clone the repo (if you have not already):

   ```bat
   git clone https://github.com/Faceplugin-ltd/FaceRecognition-ActiveLiveness-Windows.git
   cd FaceRecognition-ActiveLiveness-Windows
   ```

2. Open each release page above and download the Windows archive.
3. Extract both archives **directly** into `libs\cpu\`, not into a nested subfolder:

   ```text
   Face-Recognition-LivenessDetection-Demo-Windows/
   └── libs/cpu/
           ├── FaceRecognitionSDK.dll
           ├── FaceLivenessSDK.dll
           ├── onnxruntime.dll
           ├── onnxruntime_providers_shared.dll
           └── fpmodels/
                   ├── det.fpx
                   ├── lmk.fpx
                   ├── attr.fpx
                   ├── recog.fpx
                   ├── live.fpx
                   └── deepfake.fpx
   ```

   `det.fpx`, `lmk.fpx`, `attr.fpx`, and `recog.fpx` are the recognition models. `det.fpx`, `lmk.fpx`, and `live.fpx` load when liveness starts. `deepfake.fpx` loads on the first deepfake call.

4. Install the Python dependencies:

   ```bat
   pip install -r requirements.txt
   ```

Both libraries load from that one folder. See [libs/README.md](libs/README.md).

## Start the API

```bat
python app.py
```

API and demo page: **https://localhost:8094/** — or **https://&lt;this-machine-ip&gt;:8094/** from a phone on the same network. Accept the certificate warning the first time.

HTTPS is on by default because browsers only grant camera access on `localhost` or over TLS. For plain HTTP on this machine only:

```bat
set FACESDK_HTTPS=0
set FACESDK_BIND_HOST=127.0.0.1
python app.py
```

The API starts even if activation fails. Copy the **machine code** from the log and send it to FacePlugin.

| Variable | Default | Purpose |
| -------- | ------- | ------- |
| `PORT` | `8094` | port for the API and the demo page |
| `LICENSE` | `license.txt` | license file |
| `FACESDK_HTTPS` | `1` | `0` serves plain HTTP |
| `FACESDK_SSL_CERT` / `FACESDK_SSL_KEY` | *(unset)* | your own certificate instead of the self-signed one |
| `FACESDK_BIND_HOST` | `0.0.0.0` | listen address; `127.0.0.1` for this machine only |
| `FACESDK_THREADS` | `8` | waitress worker threads (HTTP only) |
| `FACESDK_RECORDINGS` | `recordings\` | where check recordings are written |
| `FACESDK_RECORDINGS_ENABLED` | `1` | `0` turns off recording storage; videos are then verified inline and deleted |
| `FACESDK_SCRATCH` | the system temp folder | where an inline video sits while it is analysed |
| `FACESDK_MAX_UPLOAD_MB` | `64` | largest request; videos are a few MB |

## SDK License

Licenses are **offline** and bound to your machine. Offline cryptography is pre-packaged within the SDKs — no third-party licensing libraries or external OpenSSL installations are required.

### How to get a license

1. **Start the server** ([above](#start-the-api)). A license is not required for the first start.
2. **Copy the machine code** from the terminal, or fetch it with `GET /api/v1/machinecode`.
3. **Send that machine code** to FacePlugin ([contact](#contact)). We will issue a license key for that code.
4. **Activate** with the license key:

```bat
:: After python app.py, paste the license key at the terminal prompt. You can try 3 times.

:: Or paste the license key into .\license.txt (overwrite the file), then:

curl -sk -X POST https://localhost:8094/api/v1/activate -H "Content-Type: text/plain" --data-binary @license.txt
```

Use the machine code from the PC where you will deploy. **Windows machine codes are unique to each PC.**

### License capabilities

This app drives **two** SDKs, and each keeps its own license state. One key is fed to both, and the reply says what each accepted.

```bat
curl -sk https://localhost:8094/api/v1/licenseStatus
```

A **level 2+** key licenses recognition and liveness together, which is what the active check needs. A key covering only one still works: the other feature reports itself unlicensed instead of taking the server down, and `licenseStatus` shows each SDK separately under `sdks`.

## Active liveness check

This is what the product is for. **Passive liveness** answers *is this photo a real face?*; **active liveness** answers *is there a real person in front of the camera right now, doing what I just asked?* — and it is answered on the server, from the video, so the browser cannot forge it.

The default **head-circle** mode takes about 5 seconds. The **classic** mode (`?mode=classic`) steps through turn left, turn right, blink and one extra.

### 1. The server issues the challenge

```bat
curl -sk -X POST https://localhost:8094/api/v1/liveness/session -H "Content-Type: application/json" -d "{\"mode\":\"circle\"}"
```

The server picks the steps and their order, the head circle's **start point and rotation**, and the delay before each instruction, and returns them with a single-use nonce and an expiry. The browser must perform exactly that.

### 2. The browser runs it, and uploads only on a pass

The page runs the check on device with ONNX Runtime Web, recording at 10 fps. **Only if it passes there** is the recording uploaded — a failed attempt is the user's to retry, and there is nothing to learn from analysing a video already known not to show the scenario.

```
POST /api/v1/recordings?ext=webm      the video as the raw body → {id}
```

With `FACESDK_RECORDINGS_ENABLED=0` this route answers `403` and nothing is stored. The page then sends the video with the verify request instead (step 3).

### 3. The server verifies the video

```
POST /api/v1/liveness/session/{id}/verify   {nonce, result, recordingId}
```

Or, without storing anything, send the video inline as `multipart/form-data`:

```bash
curl -sk -X POST https://localhost:8094/api/v1/liveness/session/$SESSION_ID/verify   -F nonce=$NONCE -F 'result={"passed":true}' -F video=@check.webm
```

The inline video is kept in memory, written to the system temp folder only while it is analysed, and deleted before the reply. Set `FACESDK_SCRATCH` to use another folder. The analysis is the same as for a stored recording.

[`video_analysis.py`](video_analysis.py) decides, in the order the checks are cheapest and most decisive:

1. **Passive liveness on frame 0** — a photo, a screen or a replay is rejected before any expensive work.
2. **Track the face across every frame** — one face, one track, start to finish. A second track id, a jump in position or a jump in size fails the check.
3. **Check the movement is the scenario that was issued** — the circle must start in the sector the server chose and go round the right way; turns and tilts must reach the right angle in the right direction; the blink is read from the eye attributes, inside its own window: the last 15% of the video after a head circle, or in classic mode the blink step's equal share of the video (step 2 of 4 is 25%–50% of the frames, step 3 of 4 is 50%–75%).

The reply carries the verdict plus `frames`, `tracked`, `passive`, per-step outcomes and a `timings` block. A 13-second check is analysed in about **5 seconds** on CPU.

`verify` answers `200` with `passed: false` for a failed check, and an error status when the *session* cannot be redeemed: `403` wrong nonce, `404` unknown, `409` already used, `410` expired. Sessions are single use, so a retry needs a new one — which is what the page's **Try again** button does.

A page that merely claims it passed is rejected, and so is a replayed session, a reused nonce or an expired one.

## Try it

### Health

```bat
curl -sk https://localhost:8094/api/v1/health
```

### Security

The demo listens on **every interface** over HTTPS so a phone on your network can reach it, and sends `Access-Control-Allow-Origin: *`. Both are conveniences for a demo.

| Variable | Purpose |
| -------- | ------- |
| `FACESDK_BIND_HOST` | Set `127.0.0.1` to listen on this machine only. |
| `FACESDK_SSL_CERT` / `FACESDK_SSL_KEY` | A real certificate instead of the self-signed one. |
| `FACESDK_RECORDINGS_ENABLED` | `0` turns off recording storage. Checks still verify the full video, sent inline and deleted after analysis. |

`POST /api/v1/activate` overwrites `license.txt` and is **not authenticated** — the same behaviour as the stand-alone apps. Do not expose this server to an untrusted network.

Recordings hold biometric data. They are written to `recordings\`, never served back over HTTP, and are gitignored.

### Postman

Import [`postman/FaceRecognitionLiveness-API.postman_collection.json`](postman/FaceRecognitionLiveness-API.postman_collection.json).

Default base URL: `https://127.0.0.1:8094`. Routes are `/api/v1/*`; the older `/api/*` paths still work. The certificate is self-signed, so turn off **Settings → General → SSL certificate verification**, or start with `FACESDK_HTTPS=0` and use `http://127.0.0.1:8094`.

The **Liveness session** folder runs the whole active check in four numbered requests, carrying the session id, nonce and recording id between them. See [postman/README.md](postman/README.md).

### Demo UI

Open **https://localhost:8094/**. The result screen shows what the server found in your recording: passive liveness on the first frame with its score, how many frames were tracked, and each step of the scenario with the reason it failed.

**Download video** and **Download data** on that screen give you the recording and its metadata — the easiest way to get a real video to replay against the API.

## Setup on your own app

`demo/` is plain HTML, CSS and JavaScript — no framework, no build step. Copy it and point `data-api-base` on `<body>` at your server.

The part worth keeping is the contract, not the UI:

1. `POST /liveness/session` → run the plan you are given, with the circle start and direction the server chose.
2. Only if your own check passed, send the video: upload it to `/recordings`, or attach it to the next step.
3. `POST /liveness/session/{id}/verify` with the `recordingId`, or with the video inline as multipart `video` → show the **server's** verdict, not your own.

[`demo/js/liveness/server-session.js`](demo/js/liveness/server-session.js) is that whole client side, in about a hundred lines.

## About SDK

[`sdk.py`](sdk.py) is the Python binding to **both** native libraries. They export the same symbol names, so every call goes through the handle of the library it belongs to — never a bare symbol lookup.

**1. Get the machine code and request a license**

```python
import sdk

print(sdk.get_machine_code())
```

**2. Activate, then initialize**

```python
sdk.activate("license.txt")       # {"recognition": 0, "liveness": 0}
sdk.init_sdk()                    # {"recognition": 0, "liveness": 0}
sdk.get_license_status()          # combined, with each SDK under "sdks"
sdk.warm_up()                     # load the models before the first request
```

**3. Call the engines**

```python
sdk.liveness(base64_image)                    # passive liveness: real or spoof
sdk.detect(base64_image)                      # faces, pose, attributes
sdk.face_attribute(base64_image)              # attributes without the quality models
sdk.quality(base64_image)                     # ICAO-style quality checks
sdk.feature(base64_image)                     # face template
sdk.match(base64_image1, base64_image2)       # 1:1 verification
sdk.similarity(feature1_b64, feature2_b64)    # compare two templates
```

**4. Track a face across a video**

```python
with sdk.tracker_session():                   # one session at a time
    sdk.vw_add_frame(base64_frame)
    events = sdk.vw_poll_events()             # per-frame pose, box, track id
```

**5. Issue and verify an active-liveness check**

[`liveness_session.py`](liveness_session.py) issues and redeems the sessions, and [`video_analysis.py`](video_analysis.py) is the video check:

```python
import video_analysis

analyzer = video_analysis.VideoAnalyzer(
    liveness_fn=sdk.liveness, detect_fn=sdk.face_attribute, tracker=sdk
)
verdict = analyzer.analyse("recordings/....webm", plan, step_params)
```

HTTP endpoints (all under `/api/v1`, also at `/api`): `health`, `machinecode`, `licenseStatus`, `backend`, `activate`, `liveness`, `check_liveness`, `deepfake`, `liveness_deepfake`, `liveness/session`, `liveness/session/{id}/verify`, `recordings`, `recordings/{id}/meta`, `detect`, `quality`, `match`, `feature`, `similarity`. Full reference: the Postman collection.

```bat
python -m pytest tests/ -q
```

62 tests, none of which need the native SDKs or a video file.

## Contact

<div align="left">
<a target="_blank" href="mailto:info@faceplugin.com"><img src="https://img.shields.io/badge/email-info@faceplugin.com-blue.svg?logo=gmail" alt="faceplugin.com"></a>&emsp;
<a target="_blank" href="https://t.me/FacePluginSupport"><img src="https://img.shields.io/badge/telegram-@FacePluginSupport-blue.svg?logo=telegram" alt="Telegram @FacePluginSupport"></a>&emsp;
<a target="_blank" href="https://wa.me/+14692784822"><img src="https://img.shields.io/badge/whatsapp-faceplugin-blue.svg?logo=whatsapp" alt="faceplugin.com"></a>
</div>
