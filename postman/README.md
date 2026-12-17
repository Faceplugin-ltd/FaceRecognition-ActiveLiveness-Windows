# Postman — Face Recognition + Liveness Detection demo

baseUrl: `https://127.0.0.1:8094`

Import `FaceRecognitionLiveness-API.postman_collection.json`.

Folders: Shared (health, license), Liveness (passive, one frame), Deepfake (whole frame, and liveness then deepfake), Liveness session (the
active check: issue, upload the recording, verify), Face recognition (detection, quality,
1:1 verification, templates), Demo page.

## The self-signed certificate

The launchers serve HTTPS, because a browser only gives a page the camera on localhost
or over TLS. The certificate is generated on the spot and is not trusted by anything, so
either:

- turn off **Settings → General → SSL certificate verification** in Postman, or
- start with `FACESDK_HTTPS=0` and set `baseUrl` to `http://127.0.0.1:8094`.

## Running the active check from Postman

The four numbered requests in **Liveness session** go in order, and the test scripts
carry `sessionId`, `nonce` and `recordingId` between them:

1. **Issue a session** — the server picks the challenges, the head circle's start point
   and direction, and the prompt delays, and returns them with a single-use nonce.
2. **Upload the recording** — the video itself, as the raw body. Pick the file under
   Body → binary.
3. **Store the metadata** — optional, saved beside the video.
4. **Verify from the video** — the server runs passive liveness on frame 0, tracks the
   face across every frame, and checks the movement is the scenario it issued.

A failed check is `200` with `passed: false` and the reasons. A session that cannot be
redeemed is an error status: `403` wrong nonce, `404` unknown, `409` already used,
`410` expired. Sessions are single use, so a retry needs a new one.

To get a real recording to try this with, open the demo page in a browser, run a check,
and use **Download video** on the result screen.

There is no `/docs` route on this app; the collection is the API reference.
