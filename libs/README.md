# Native runtimes

Two separate SDKs, each in its own folder. They are not interchangeable and both are
needed: the demo checks liveness with one and recognises faces with the other.

```
libs/recognition/cpu/   FaceRecognitionSDK.dll, facerec.dll, far.fpk, ...
libs/liveness/cpu/      FaceLivenessSDK.dll,    facerec.dll, fal.fpk, ...
```

Each folder also carries its own copy of the shared dependencies (onnxruntime, the
MSVC redistributables). Keep them separate — do not merge the two folders, and do not
delete one SDK's copy of a file because the other already has it. The two SDKs are
built against different versions, and `app.py` puts both folders on the search path so
each resolves its own.

The binaries are not in git. Download them from the release for your platform and
unpack into the folders above.
