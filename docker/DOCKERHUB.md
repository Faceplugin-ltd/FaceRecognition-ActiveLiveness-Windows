# Face Recognition SDK + Active Liveness Detection

Fully on-premise **face recognition** and **active liveness detection** in one container. A browser
runs a randomised challenge (head circle, blink) and the **server verifies it from the recorded
video** — passive liveness, face tracking, then the movement itself. Includes **1:1 face verification**,
face detection and ICAO-style quality checks.

No cloud, no API keys, no biometric data leaving your infrastructure. Built for **eKYC**, onboarding,
access control, attendance and identity verification.

**Anti-spoofing:** stops printed photos, phone and monitor replays, spliced video, person swaps and
forged browser results.

## Quick start

```bash
docker run -d --name faceplugin-face-recognition-liveness \
  --shm-size=2gb --privileged \
  -p 8094:8094 \
  -v /etc/machine-id:/etc/machine-id:ro \
  -v "$PWD/license.txt:/app/license.txt:ro" \
  faceplugin/face-recognition-liveness-sdk:latest
```

Open **https://localhost:8094/** and run a liveness check. Accept the certificate warning: the
container serves HTTPS with a self-signed certificate, because browsers only grant camera access on
`localhost` or over TLS.

> Start it exactly like this. A plain `docker run` gives the container its own `/etc/machine-id`, so
> the license machine code will not match the host and the key will stop working.

## Get a license

The API starts without one. Fetch the machine code, send it to us, then activate:

```bash
curl -sk https://localhost:8094/api/v1/machinecode

curl -sk -X POST https://localhost:8094/api/v1/activate \
  -H "Content-Type: text/plain" --data-binary @license.txt
```

A **level 2+** key licenses recognition and liveness together, which is what the active check needs.
`GET /api/v1/licenseStatus` shows each SDK's state separately. Licenses are offline and bound to the
host — [contact us](mailto:info@faceplugin.com) for a key.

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

1. **The server issues the challenge** — which steps, in which order, the head circle's start point
   and rotation, and the prompt delays, with a single-use nonce and an expiry.
2. **The browser runs it** on device with ONNX Runtime Web, at 10 fps.
3. **Only a local pass uploads the video.**
4. **The server decides from the video** — passive liveness on frame 0, then it tracks the face
   across every frame, then it checks the movement is the scenario it issued.

A page that merely claims it passed is rejected, and so is a replayed session, a reused nonce or an
expired one. A 13-second check is analysed in about **5 seconds** on CPU.

```
POST /api/v1/liveness/session              {"mode":"circle"}  → plan, stepParams, nonce, expiry
POST /api/v1/recordings?ext=webm           the video as the raw body → {id}
POST /api/v1/liveness/session/<id>/verify  {nonce, result, recordingId} → verdict + analysis
```

`verify` answers `200` with `passed:false` for a failed check, and `403` wrong nonce / `404` unknown /
`409` already used / `410` expired for a session that cannot be redeemed. Sessions are single use.

## Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `PORT` | `8094` | API and demo page |
| `LICENSE` | `/app/license.txt` | license file |
| `FACESDK_HTTPS` | `1` | `0` serves plain HTTP (behind your own TLS proxy) |
| `FACESDK_SSL_CERT` / `FACESDK_SSL_KEY` | — | your certificate instead of the self-signed one |
| `FACESDK_BIND_HOST` | `0.0.0.0` | listen address |
| `FACESDK_RECORDINGS` | `/app/recordings` | where check recordings are written |
| `FACESDK_RECORDINGS_ENABLED` | `1` | `0` turns off recording storage |
| `FACESDK_THREADS` | `8` | worker threads (HTTP only) |

Mount a volume at `/app/recordings` to keep the recordings.

## A note on the recognition engine

The image ships the **Lite** recognition engine. Lite is the right choice here: this product
runs the engine over every frame of a recorded video, so a per-call difference is multiplied
by a hundred or more. Measured on one machine, CPU-only, against the Plus engine:
`detect` 130 ms vs 567 ms, `face_attribute` 31 ms vs 562 ms, `getFeature` 108 ms vs 1008 ms.
That is the difference between a verdict in about 5 seconds and one taking well over 20.

Plus is worth it where the extra recognition accuracy pays — a 1:1 comparison on a still
photo — not for a video liveness check.

## Requirements

| Item | Minimum | Recommended |
| --- | --- | --- |
| CPU | 4 cores | 8 cores |
| RAM | 8 GB | 16 GB |
| Shared memory | 2 GB (`--shm-size=2gb`) | — |
| Client | Chrome, Edge or Firefox with a camera | — |

CPU-only. The server decodes and analyses a whole video per check, so it wants more CPU than the
single-image products.

## Notes

- **Security.** The container serves a self-signed certificate and sends
  `Access-Control-Allow-Origin: *`, and `POST /activate` overwrites the license file
  unauthenticated. Put it behind a reverse proxy with a real certificate, and narrow CORS, before
  exposing it beyond your own network.
- **Biometric data.** Recordings and enrolled faces stay in the container (or your mounted volumes)
  and are never served back over HTTP. Keep them only as long as you need them, and get your users'
  consent.
- **Limits.** This stops photos, screens, replays, spliced video and forged browser results. It
  cannot reliably stop a real-time deepfake through a virtual camera or a high-quality 3D mask;
  those need injection detection and device attestation.

## Other FacePlugin products

| Product | Where |
| --- | --- |
| Face Recognition | [Docker Hub](https://hub.docker.com/r/faceplugin/face-recognition) · [GitHub](https://github.com/Faceplugin-ltd/FaceRecognition-Docker) |
| Face Liveness Detection | [Docker Hub](https://hub.docker.com/r/faceplugin/face-liveness) · [GitHub](https://github.com/Faceplugin-ltd/FaceLivenessDetection-Docker) |
| Face Recognition + Liveness — Android | [GitHub](https://github.com/Faceplugin-ltd/FaceRecognition-LivenessDetection-Android) |
| Face Recognition + Liveness — iOS | [GitHub](https://github.com/Faceplugin-ltd/FaceRecognition-LivenessDetection-iOS) |
| Face Recognition — Windows (native) | [GitHub](https://github.com/Faceplugin-ltd/FaceRecognition-Windows) |
| Face Liveness Detection — Windows (native) | [GitHub](https://github.com/Faceplugin-ltd/FaceLivenessDetection-Windows) |
| **This image, source** | [FaceRecognition-ActiveLiveness-Docker](https://github.com/Faceplugin-ltd/FaceRecognition-ActiveLiveness-Docker) |
| This image, native Windows build | [FaceRecognition-ActiveLiveness-Windows](https://github.com/Faceplugin-ltd/FaceRecognition-ActiveLiveness-Windows) |

## Contact

🌐 [faceplugin.com](https://faceplugin.com) &nbsp;·&nbsp; 🛟 [doc.faceplugin.com](https://doc.faceplugin.com)
&nbsp;·&nbsp; 🤗 [Hugging Face](https://huggingface.co/FacePlugin-Ltd)

📧 [info@faceplugin.com](mailto:info@faceplugin.com) &nbsp;·&nbsp;
💬 [Telegram @FacePluginSupport](https://t.me/FacePluginSupport) &nbsp;·&nbsp;
📱 [WhatsApp](https://wa.me/+14692784822)
