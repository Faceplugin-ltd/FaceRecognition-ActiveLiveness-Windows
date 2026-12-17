# Native runtime

Both SDKs and every model live in one folder. Recognition and liveness are not
separate trees.

```text
libs\cpu\
    FaceRecognitionSDK.dll
    FaceLivenessSDK.dll
    onnxruntime.dll
    onnxruntime_providers_shared.dll
    fpmodels\det.fpx
    fpmodels\lmk.fpx
    fpmodels\attr.fpx
    fpmodels\recog.fpx
    fpmodels\live.fpx
    fpmodels\deepfake.fpx
```

`python app.py` puts `libs\cpu` on `PATH` and loads each SDK by its own file name.
The two libraries still export the same symbol names, so each call goes through the
handle of the library it belongs to.

The binaries are not in git. Download them from the release for your platform and
unpack into `libs\cpu\`.
